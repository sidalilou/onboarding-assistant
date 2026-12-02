<#
.SYNOPSIS
  Tests de bout en bout du mode réseau entreprise (spoke + hub de test, infra/test-hub).

.DESCRIPTION
  Rejoue les vérifications et rassemble les preuves dans un dossier (hors dépôt) :
  1. configuration effective (Foundry privé + injection VNet, ACR/Key Vault privés, routes, appairages) ;
  2. accès public refusé : invocation de l'agent depuis ce poste (403 attendu hors fenêtre de déploiement) ;
  3. sonde réseau dans le sous-réseau du serveur MCP (tâche Container Apps `job-netprobe`) : DNS privé,
     endpoints privés, API ITSM du faux site par le hub, FQDN autorisés et refusés, invocation de l'agent
     (pilot_status, knowledge_probe, model_probe, workiq_probe) par l'endpoint privé ;
  4. journaux du pare-feu du hub (AZFWApplicationRule, AZFWNetworkRule) : flux autorisés et refusés par source ;
  5. Application Insights de l'agent (requêtes et dépendances récentes).
  Aucun secret n'est affiché ; les identifiants restent dans le dossier de preuves local.

.PARAMETER HubDeployment
  Nom du déploiement d'abonnement du hub de test (az deployment sub create --name ...).
.PARAMETER Minutes
  Fenêtre des requêtes de journaux.
.PARAMETER SkipProbe
  Ne relance pas la tâche de sonde (réutilise ses derniers journaux).
#>
param(
    [string]$HubDeployment = 'poc-onb-hubtest-lab',
    [int]$Minutes = 60,
    [switch]$SkipProbe,
    [switch]$UpdateHub,
    [switch]$HubOnly,
    [string]$OutDir = (Join-Path $env:TEMP ("poc-onb-e2e-" + (Get-Date -Format 'yyyyMMdd-HHmmss')))
)
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
New-Item -ItemType Directory -Force $OutDir | Out-Null
$results = [System.Collections.Generic.List[object]]::new()

function Add-Result([string]$Test, [bool]$Pass, [string]$Detail) {
    $results.Add([pscustomobject]@{ Test = $Test; Result = $(if ($Pass) { 'PASS' } else { 'FAIL' }); Detail = $Detail })
}
function Save([string]$Name, $Object) {
    $Object | ConvertTo-Json -Depth 20 | Set-Content -Encoding utf8 (Join-Path $OutDir $Name)
}
function Invoke-Az { $out = & az @args -o json 2>$null; if ($LASTEXITCODE -ne 0) { return $null }; $out | ConvertFrom-Json }
function Get-Token([string]$Resource) { (az account get-access-token --resource $Resource -o json | ConvertFrom-Json).accessToken }
function Invoke-Kql([string]$Url, [string]$Resource, [string]$Query) {
    $body = @{ query = $Query; timespan = "PT${Minutes}M" } | ConvertTo-Json
    $r = Invoke-RestMethod -Method Post -Uri $Url -Headers @{ Authorization = "Bearer $(Get-Token $Resource)" } `
        -ContentType 'application/json' -Body $body
    $t = $r.tables[0]
    foreach ($row in $t.rows) {
        $o = [ordered]@{}; for ($i = 0; $i -lt $t.columns.Count; $i++) { $o[$t.columns[$i].name] = $row[$i] }
        [pscustomobject]$o
    }
}

$env_ = @{}
azd env get-values | ForEach-Object { if ($_ -match '^([A-Z0-9_]+)="?(.*?)"?$') { $env_[$Matches[1]] = $Matches[2] } }
$rg = $env_['AZURE_RESOURCE_GROUP']; $account = $env_['AZURE_AI_ACCOUNT_NAME']; $endpoint = $env_['AZURE_AI_PROJECT_ENDPOINT']
$hub = (Invoke-Az deployment sub show -n $HubDeployment).properties.outputs

if ($UpdateHub) {
    # Deuxième passe du hub de test : appairage retour, liens DNS, tâche de sonde et ses cibles.
    $cae = Invoke-Az containerapp env show -g $rg -n "cae-poc-onb-$($env_['AZURE_ENV_NAME'])"
    $mcp = (Invoke-Az containerapp list -g $rg) | Where-Object name -like 'ca-mcp-*' | Select-Object -First 1
    $ingest = ([regex]'IngestionEndpoint=([^;]+)').Match($env_['APPLICATIONINSIGHTS_CONNECTION_STRING']).Groups[1].Value
    $kvHost = "$($env_['AZURE_KEY_VAULT_NAME']).vault.azure.net"
    $inv = "$endpoint/agents/onboarding-assistant/endpoint/protocols/invocations?api-version=v1"
    $targets = @(
        @{ name = 'foundry-services'; url = "https://$account.services.ai.azure.com/"; expect = 'private' }
        @{ name = 'foundry-cognitiveservices'; url = "https://$account.cognitiveservices.azure.com/"; expect = 'private' }
        @{ name = 'foundry-openai'; url = "https://$account.openai.azure.com/"; expect = 'private' }
        @{ name = 'acr'; url = "https://$($env_['AZURE_CONTAINER_REGISTRY_ENDPOINT'])/v2/"; expect = 'private' }
        @{ name = 'key-vault'; url = "https://$kvHost/healthstatus"; expect = 'private' }
        @{ name = 'mcp-internal-healthz'; url = "https://$($mcp.properties.configuration.ingress.fqdn)/healthz"; expect = 'private-ok'; show = $true; timeout = 90 }
        @{ name = 'site-itsm-via-hub'; url = "$($hub.SITE_ITSM_URL.value)/api/categories"; expect = 'private-ok'; headers = @{ 'X-Dev-User' = 'collaborateur' }; timeout = 60 }
        @{ name = 'entra-id'; url = 'https://login.microsoftonline.com/common/v2.0/.well-known/openid-configuration'; expect = 'allowed' }
        @{ name = 'bot-framework'; url = 'https://login.botframework.com/v1/.well-known/openidconfiguration'; expect = 'allowed' }
        @{ name = 'app-insights-ingestion'; url = $ingest; expect = 'allowed' }
        @{ name = 'work-iq'; url = 'https://workiq.svc.cloud.microsoft/mcp'; expect = 'allowed' }
        @{ name = 'agent365'; url = 'https://agent365.svc.cloud.microsoft/'; expect = 'allowed' }
        @{ name = 'internet-example'; url = 'https://www.example.com/'; expect = 'denied' }
        @{ name = 'internet-pypi'; url = 'https://pypi.org/simple/'; expect = 'denied' }
        @{ name = 'internet-github'; url = 'https://github.com/'; expect = 'denied' }
    )
    foreach ($st in (Invoke-Az storage account list -g $rg)) {
        $targets += @{ name = "storage-$($st.name)"; url = $st.primaryEndpoints.blob; expect = 'private' }
    }
    $tasks = @(
        @{ body = @{ task = 'pilot_status' }; contains = '"itsmMode":"mcp"' }
        @{ body = @{ task = 'knowledge_probe'; query = 'procédure MFA' }; contains = '"citations":["' }
        @{ body = @{ task = 'model_probe' }; contains = '"answered":true' }
        @{ body = @{ task = 'workiq_probe' }; contains = '"task":"workiq_probe"' }
        @{ body = @{ task = 'itsm_e2e' }; contains = '"itsmMode":"mcp","ok":true' }
    )
    foreach ($t in $tasks) {
        $targets += @{ name = "agent-$($t.body.task)"; url = $inv; method = 'POST'; body = $t.body; auth = 'https://ai.azure.com'
            expect = 'private-ok'; contains = $t.contains; show = $true; timeout = 180 }
    }
    $env:NETPROBE_TARGETS = ConvertTo-Json -Depth 6 -Compress $targets
    $env:SPOKE_VNET_ID = $env_['AZURE_VNET_ID']; $env:SPOKE_ACA_ENVIRONMENT_ID = $cae.id; $env:SPOKE_FOUNDRY_ACCOUNT_NAME = $account
    $env:SITE_ITSM_IMAGE = "$($hub.SITE_ACR_NAME.value).azurecr.io/site-itsm:1"; $env:AZURE_LOCATION = $env_['AZURE_LOCATION']
    az deployment sub create --name $HubDeployment --location $env_['AZURE_LOCATION'] --parameters infra/test-hub/lab.bicepparam -o none
    if ($LASTEXITCODE -ne 0) { throw 'Deuxième passe du hub de test en échec.' }
    $hub = (Invoke-Az deployment sub show -n $HubDeployment).properties.outputs
    if ($HubOnly) { Write-Host 'Hub de test mis à jour.'; return }
}
$hubRg = $hub.HUB_RESOURCE_GROUP.value

# 1. Configuration effective (plan de contrôle)
$acc = Invoke-Az cognitiveservices account show -g $rg -n $account
$inj = $acc.properties.networkInjections | Select-Object -First 1
Save 'config-foundry.json' @{ publicNetworkAccess = $acc.properties.publicNetworkAccess; networkAcls = $acc.properties.networkAcls; networkInjections = $acc.properties.networkInjections }
Add-Result 'Foundry : injection VNet de l''Agent Host' ([bool]$inj -and $inj.subnetArmId -like '*/subnets/snet-agent') "$($inj.scenario) -> $(($inj.subnetArmId -split '/')[-3,-1] -join '/')"
$pna = $acc.properties.publicNetworkAccess; $ipRules = @($acc.properties.networkAcls.ipRules).Count
Add-Result 'Foundry : accès public' ($pna -eq 'Disabled' -or ($acc.properties.networkAcls.defaultAction -eq 'Deny')) "publicNetworkAccess=$pna, defaultAction=$($acc.properties.networkAcls.defaultAction), ipRules=$ipRules"
$acr = Invoke-Az acr show -n $env_['AZURE_CONTAINER_REGISTRY_NAME']
Add-Result 'ACR : accès public coupé' ($acr.publicNetworkAccess -eq 'Disabled') "sku=$($acr.sku.name), publicNetworkAccess=$($acr.publicNetworkAccess)"
$kv = Invoke-Az keyvault show -n $env_['AZURE_KEY_VAULT_NAME']
Add-Result 'Key Vault : accès public coupé' ($kv.properties.publicNetworkAccess -eq 'Disabled') "publicNetworkAccess=$($kv.properties.publicNetworkAccess)"
$vnet = Invoke-Az network vnet show -g $rg -n "vnet-poc-onb-$($env_['AZURE_ENV_NAME'])"
$peer = $vnet.virtualNetworkPeerings | Select-Object -First 1
Add-Result 'Appairage spoke <-> hub' ($peer.peeringState -eq 'Connected') "$($peer.name): $($peer.peeringState)"
$rt = $vnet.subnets | Where-Object { $_.routeTable } | ForEach-Object { $_.name }
Add-Result 'Route 0.0.0.0/0 vers le pare-feu' (($rt -contains 'snet-agent') -and ($rt -contains 'snet-aca')) ("sous-réseaux routés : " + ($rt -join ', '))
$pes = Invoke-Az network private-endpoint list -g $rg
Add-Result 'Endpoints privés approuvés' (@($pes | Where-Object { $_.privateLinkServiceConnections[0].privateLinkServiceConnectionState.status -eq 'Approved' }).Count -ge 3) (($pes | ForEach-Object { $_.name }) -join ', ')

# 2. Accès public depuis ce poste (hors réseau)
$code = curl.exe -s -o NUL -w '%{http_code}' -X POST "$endpoint/agents/onboarding-assistant/endpoint/protocols/invocations?api-version=v1" `
    -H "Authorization: Bearer $(Get-Token 'https://ai.azure.com')" -H 'Content-Type: application/json' --data '{\"task\":\"pilot_status\"}'
$window = $ipRules -gt 0
Add-Result 'Invocation depuis Internet (ce poste)' ($(if ($window) { $true } else { $code -eq '403' })) "HTTP $code$(if ($window) { ' (fenêtre de déploiement ouverte : IP du poste admise)' } else { ' (accès public coupé)' })"

# 3. Sonde réseau dans le sous-réseau Container Apps
$law = (Invoke-Az monitor log-analytics workspace show -g $rg -n "log-poc-onb-$($env_['AZURE_ENV_NAME'])").customerId
$lawUrl = "https://api.loganalytics.io/v1/workspaces/$law/query"
$job = $hub.PROBE_JOB_NAME.value
if ($job) {
    if (-not $SkipProbe) {
        $exec = (Invoke-Az containerapp job start -g $rg -n $job).name
        Write-Host "Sonde lancée : $exec"
        do { Start-Sleep 15; $st = (Invoke-Az containerapp job execution show -g $rg -n $job --job-execution-name $exec).properties.status } while ($st -in 'Running', 'Processing', $null)
        Write-Host "Sonde terminée : $st ; attente de l'ingestion des journaux"
    }
    $rows = @()
    for ($i = 0; $i -lt 20 -and -not ($rows | Where-Object { $_.Log -like 'NETPROBE_SUMMARY*' }); $i++) {
        if ($i) { Start-Sleep 30 }
        $filter = if ($exec) { "| where ContainerGroupName startswith '$exec'" } else { '' }
        $rows = @(Invoke-Kql $lawUrl 'https://api.loganalytics.io' "ContainerAppConsoleLogs $filter | where Log startswith 'NETPROBE' | project TimeGenerated, ContainerGroupName, Log | order by TimeGenerated asc")
        if (-not $exec -and $rows) { $last = ($rows | Select-Object -Last 1).ContainerGroupName; $rows = @($rows | Where-Object ContainerGroupName -eq $last) }
    }
    $probe = $rows | Where-Object { $_.Log -like 'NETPROBE {*' } | ForEach-Object { ($_.Log -replace '^NETPROBE ', '') | ConvertFrom-Json }
    Save 'netprobe.json' $probe
    foreach ($p in $probe) {
        $d = "ips=$(@($p.ips) -join ',') status=$($p.status) $($p.error)"
        if ($p.body) { $d += " body=$($p.body.Substring(0, [Math]::Min(300, $p.body.Length)))" }
        Add-Result "Sonde [$($p.expect)] $($p.name)" ([bool]$p.pass) $d
    }
    if (-not $probe) { Add-Result 'Sonde réseau' $false 'aucune ligne NETPROBE dans Log Analytics' }
} else {
    Add-Result 'Sonde réseau' $false 'tâche job-netprobe absente (deuxième passe du hub de test non faite)'
}

# 4. Journaux du pare-feu du hub
$hubLaw = $hub.HUB_LOG_ANALYTICS_CUSTOMER_ID.value
$hubUrl = "https://api.loganalytics.io/v1/workspaces/$hubLaw/query"
$app = @(Invoke-Kql $hubUrl 'https://api.loganalytics.io' @'
AZFWApplicationRule
| extend Subnet = case(ipv4_is_in_range(SourceIp, "10.150.0.0/24"), "snet-agent", ipv4_is_in_range(SourceIp, "10.150.2.0/27"), "snet-aca", "autre")
| summarize Count = count(), Last = max(TimeGenerated) by Subnet, Fqdn, Action
| order by Subnet asc, Action asc, Count desc
'@)
$net = @(Invoke-Kql $hubUrl 'https://api.loganalytics.io' @'
AZFWNetworkRule
| extend Subnet = case(ipv4_is_in_range(SourceIp, "10.150.0.0/24"), "snet-agent", ipv4_is_in_range(SourceIp, "10.150.2.0/27"), "snet-aca", "autre")
| summarize Count = count(), Last = max(TimeGenerated) by Subnet, DestinationIp, DestinationPort, Action
| order by Subnet asc, Count desc
'@)
Save 'firewall-application.json' $app; Save 'firewall-network.json' $net
Add-Result 'Pare-feu : sorties autorisées journalisées' (@($app | Where-Object Action -eq 'Allow').Count -gt 0) ((($app | Where-Object Action -eq 'Allow' | ForEach-Object { "$($_.Subnet):$($_.Fqdn)" }) | Select-Object -Unique) -join ', ')
Add-Result 'Pare-feu : sorties refusées journalisées' (@($app | Where-Object Action -eq 'Deny').Count -gt 0) ((($app | Where-Object Action -eq 'Deny' | ForEach-Object { "$($_.Subnet):$($_.Fqdn)" }) | Select-Object -Unique) -join ', ')
Add-Result 'Pare-feu : spoke -> site ITSM (443)' (@($net | Where-Object { $_.Action -eq 'Allow' -and $_.DestinationPort -eq 443 }).Count -gt 0) ((($net | ForEach-Object { "$($_.Subnet)->$($_.DestinationIp):$($_.DestinationPort) $($_.Action)" }) | Select-Object -Unique) -join ', ')

# 5. Application Insights de l'agent
$appId = (Invoke-Az resource show --ids $env_['AZURE_APPLICATION_INSIGHTS_RESOURCE_ID']).properties.AppId
$ai = @(Invoke-Kql "https://api.applicationinsights.io/v1/apps/$appId/query" 'https://api.applicationinsights.io' @'
union requests, dependencies
| summarize Count = count(), Failed = countif(success == false) by itemType, cloud_RoleName, name = tostring(split(name, "?")[0])
| order by Count desc | take 40
'@)
Save 'appinsights.json' $ai
Add-Result 'Application Insights : télémétrie de l''agent' ($ai.Count -gt 0) ((($ai | Select-Object -First 8 | ForEach-Object { "$($_.itemType) $($_.name) x$($_.Count)" })) -join '; ')

$results | Format-Table -AutoSize -Wrap | Out-String -Width 220 | Tee-Object (Join-Path $OutDir 'resume.txt')
Save 'resume.json' $results
Write-Host "Preuves : $OutDir"
if ($results.Result -contains 'FAIL') { exit 1 }
