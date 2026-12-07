<#
.SYNOPSIS
  Remet le parcours pilote de la nouvelle arrivante à zéro pour rejouer la démo.

.DESCRIPTION
  Appelle la tâche d'invocation hébergée `pilot_reset` de l'agent :
  - supprime toutes les arrivées et demandes de démonstration persistées (retour à « aucune arrivée déclarée ») ;
  - réarme l'accueil et le suivi proactif des collaborateurs pilotes, et détache le compte de test arrivant de
    l'arrivée qu'il incarnait (jour J) ;
  - invalide les cartes technicien déjà affichées.
  Les références de conversation Teams sont conservées : inutile de réinstaller l'application.
  Données fictives uniquement ; aucune action sur des comptes, droits ou équipements réels.

.PARAMETER RestartMcp
  Redémarre aussi la révision ACA du serveur MCP (état en mémoire remis à zéro).
#>
param(
    [switch]$RestartMcp,
    [string]$AgentName = 'onboarding-assistant'
)
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')

$values = @{}
azd env get-values | ForEach-Object {
    if ($_ -match '^([A-Z0-9_]+)="?(.*?)"?$') { $values[$Matches[1]] = $Matches[2] }
}
$endpoint = $values['AZURE_AI_PROJECT_ENDPOINT']
if (-not $endpoint) { throw 'AZURE_AI_PROJECT_ENDPOINT introuvable (azd env get-values).' }
if ($values['AZURE_SUBSCRIPTION_ID']) { az account set --subscription $values['AZURE_SUBSCRIPTION_ID'] | Out-Null }

# `azd ai agent invoke` gère le jeton et la session de l'agent hébergé (l'appel REST brut peut être refusé en 403).
$env:AZURE_DEV_USER_AGENT = 'microsoft_foundry_skill'
$out = azd ai agent invoke $AgentName --protocol invocations '{"task":"pilot_reset"}' 2>&1 | Out-String
$start = $out.IndexOf('{"task"'); if ($start -lt 0) { $start = $out.IndexOf('{') }
$json = if ($start -ge 0) { $out.Substring($start, $out.LastIndexOf('}') - $start + 1) } else { '' }
Write-Host $json
if ($LASTEXITCODE -ne 0 -or $json -notmatch '"result"') { throw 'Reset refusé ou en échec.' }
if ($json -match '"arrivalsLeft":\s*\[\s*"') { Write-Warning 'Des arrivées de démonstration restent dans la file.' }
if ($RestartMcp) {
    $rg = $values['AZURE_RESOURCE_GROUP']
    $app = az containerapp list -g $rg --query "[?contains(name,'mcp')].name | [0]" -o tsv
    if ($app) {
        $rev = az containerapp revision list -g $rg -n $app --query "[?properties.active].name | [0]" -o tsv
        az containerapp revision restart -g $rg -n $app --revision $rev | Out-Null
        Write-Host "Révision MCP redémarrée : $rev"
    }
}
Write-Host 'Prêt : file vide, historiques des agents effacés. Côté RH, écrivez librement.'
