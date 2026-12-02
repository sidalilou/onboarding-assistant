<#
.SYNOPSIS
  Mode entreprise : construit les images dans l'ACR privé et déploie l'agent hébergé sans azd remoteBuild.

.DESCRIPTION
  Avec un ACR à accès public coupé, `azd deploy` (remoteBuild = exécution rapide ACR Tasks) et `az acr build`
  sont refusés : seules les tâches authentifiées par leur identité managée système bénéficient du
  contournement `networkRuleBypassAllowedForTasks`. Ce script :
  1. crée au besoin la tâche ACR `build-image` (identité système, AcrPush, infra/acr-build-task.yaml) ;
  2. construit l'image de l'agent (et du serveur MCP avec -Mcp) ;
  3. crée une version de l'agent hébergé par l'API Foundry (image préconstruite, variables de azure.yaml
     résolues depuis l'environnement azd), puis configure son point de terminaison (activity, invocations) ;
  4. renseigne AGENT_IDENTITY_PRINCIPAL_ID / AGENT_IDENTITY_CLIENT_ID et les URL de l'agent dans azd ;
  5. avec -PublishPackage <fichier.zip> : active l'exception publique limitée à la route Activity
     (enable_m365_public_endpoint, Learn « publish-copilot-virtual-network ») et télécharge le paquet Teams
     (/microsoft365/zip) sans le soumettre au catalogue.
  Le plan de données Foundry doit être joignable : poste dans le réseau, ou fenêtre DEPLOYMENT_ALLOWED_IP.
#>
param(
    [string]$AgentName = 'onboarding-assistant',
    [switch]$Mcp,
    [switch]$SkipBuild,
    [switch]$SkipVersion,
    [string]$PublishPackage = '',
    [string]$Tag = (git rev-parse --short HEAD)
)
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
$values = @{}
azd env get-values | ForEach-Object { if ($_ -match '^([A-Z0-9_]+)="?(.*?)"?$') { $values[$Matches[1]] = $Matches[2] } }
$registry = $values['AZURE_CONTAINER_REGISTRY_NAME']; $endpoint = $values['AZURE_AI_PROJECT_ENDPOINT']
$task = 'build-image'

function Invoke-Build([string]$Image, [string]$Dockerfile) {
    $run = az acr task run -r $registry -n $task --context . --set image=$Image --set tag=$Tag `
        --set dockerfile=$Dockerfile --no-logs -o json | ConvertFrom-Json
    if ($run.status -ne 'Succeeded') { throw "Construction $Image : $($run.status) (az acr task logs -r $registry --run-id $($run.runId))" }
    Write-Host "Image $registry.azurecr.io/${Image}:$Tag ($($run.runId))"
}

if (-not $SkipBuild) {
    if (-not (az acr task show -r $registry -n $task -o json 2>$null)) {
        $principal = az acr task create -r $registry -n $task --context /dev/null --file infra/acr-build-task.yaml `
            --assign-identity '[system]' --commit-trigger-enabled false --base-image-trigger-enabled false `
            --query identity.principalId -o tsv
        az role assignment create --assignee-object-id $principal --assignee-principal-type ServicePrincipal `
            --role AcrPush --scope (az acr show -n $registry --query id -o tsv) -o none
        az acr task credential add -r $registry -n $task --login-server "$registry.azurecr.io" --use-identity '[system]' -o none
        Start-Sleep 30
    }
    Invoke-Build $AgentName 'Dockerfile'
    if ($Mcp) { Invoke-Build 'onboarding-mcp' 'mcp-server/Dockerfile' }
}

# Variables d'environnement de l'agent : celles déclarées dans azure.yaml, résolues depuis azd.
$envVars = [ordered]@{}
$lines = Get-Content azure.yaml
for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i] -match '^\s+- name: ([A-Z0-9_]+)\s*$') {
        $name = $Matches[1]
        if ($lines[$i + 1] -match '^\s+value: "?(.*?)"?\s*$') {
            $envVars[$name] = [regex]::Replace($Matches[1], '\$\{([A-Z0-9_]+)\}', { param($m) [string]$values[$m.Groups[1].Value] })
        }
    }
}
$token = (az account get-access-token --resource https://ai.azure.com -o json | ConvertFrom-Json).accessToken
$headers = @{ Authorization = "Bearer $token" }
$version = @{
    description = "Assistant d'accueil des nouveaux arrivants (POC, mode entreprise)"
    metadata    = @{ enableVnextExperience = 'true' }
    definition  = @{
        kind                    = 'hosted'
        cpu                     = '1.0'
        memory                  = '2Gi'
        environment_variables   = $envVars
        container_configuration = @{ image = "$registry.azurecr.io/${AgentName}:$Tag" }
        protocol_versions       = @(@{ protocol = 'activity'; version = '2.0.0' }, @{ protocol = 'invocations'; version = '1.0.0' })
    }
} | ConvertTo-Json -Depth 8
if (-not $SkipVersion) {
$created = Invoke-RestMethod -Method Post -Uri "$endpoint/agents/$AgentName/versions?api-version=v1" -Headers $headers `
    -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($version))
Write-Host "Version $($created.version) créée ($($created.status))"
}
$patch = @{ agent_endpoint = @{
        version_selector       = @{ version_selection_rules = @(@{ type = 'FixedRatio'; agent_version = '@latest'; traffic_percentage = 100 }) }
        protocols              = @('activity', 'invocations')
        protocol_configuration = @{ activity = $(if ($PublishPackage) { @{ enable_m365_public_endpoint = $true } } else { @{} }); invocations = @{} }
        authorization_schemes  = @(@{ type = 'BotServiceRbac' })
    } } | ConvertTo-Json -Depth 8
Invoke-RestMethod -Method Patch -Uri "$endpoint/agents/${AgentName}?api-version=v1" -Headers $headers `
    -ContentType 'application/merge-patch+json' -Body $patch | Out-Null

for ($i = 0; $i -lt 40; $i++) {
    $agent = Invoke-RestMethod -Uri "$endpoint/agents/${AgentName}?api-version=v1" -Headers $headers
    $latest = $agent.versions.latest
    if ($latest.status -in 'active', 'failed') { break }
    Start-Sleep 15
}
Write-Host "Version $($latest.version) : $($latest.status)"
$prefix = 'AGENT_' + ($AgentName.ToUpper() -replace '-', '_')
azd env set AGENT_IDENTITY_PRINCIPAL_ID $latest.instance_identity.principal_id | Out-Null
azd env set AGENT_IDENTITY_CLIENT_ID $latest.instance_identity.client_id | Out-Null
azd env set "${prefix}_VERSION" $latest.version | Out-Null
azd env set "${prefix}_INVOCATIONS_ENDPOINT" "$endpoint/agents/$AgentName/endpoint/protocols/invocations?api-version=v1" | Out-Null
if ($latest.status -ne 'active') { throw "Version $($latest.version) : $($latest.status)" }

if ($PublishPackage) {
    $request = @{
        agentDisplayName = 'Assistant accueil (entreprise)'; performBotRegistration = $true; publishScope = 'Shared'
        publishAsAutopilot = $false; appVersion = '1.0.0'; shortDescription = "Assistant d'accueil (POC, mode entreprise)"
        fullDescription = "Assistant d'accueil des nouveaux arrivants, déployé en réseau privé (POC, données fictives)."
        developerName = 'POC'; developerWebsiteUrl = 'https://www.example.com'; privacyUrl = 'https://www.example.com/privacy'
        termsOfUseUrl = 'https://www.example.com/terms'
    } | ConvertTo-Json
    Invoke-WebRequest -Method Post -Uri "$endpoint/agents/$AgentName/microsoft365/zip?api-version=v1" -Headers $headers `
        -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($request)) -OutFile $PublishPackage
    Write-Host "Paquet Teams : $PublishPackage (non soumis ; publication : POST /microsoft365/publish)"
}