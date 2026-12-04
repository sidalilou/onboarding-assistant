<#
.SYNOPSIS
  Remet le parcours pilote de la nouvelle arrivante à zéro pour rejouer la démo.

.DESCRIPTION
  Appelle la tâche d'invocation hébergée `pilot_reset` de l'agent :
  - supprime toutes les arrivées et demandes de démonstration persistées (retour à « aucune arrivée déclarée ») ;
  - réarme l'accueil et le suivi proactif des collaborateurs pilotes ;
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

$token = az account get-access-token --resource https://ai.azure.com --query accessToken -o tsv
$body = New-TemporaryFile
try {
    [IO.File]::WriteAllText($body, '{"task":"pilot_reset"}', [Text.Encoding]::ASCII)
    $url = "$endpoint/agents/$AgentName/endpoint/protocols/invocations?api-version=v1"
    $out = curl.exe -sS -w "`n%{http_code}" -X POST $url -H "Authorization: Bearer $token" `
        -H 'Content-Type: application/json' --data-binary "@$body"
} finally { Remove-Item $body -ErrorAction SilentlyContinue }
$lines = $out -split "`n"
$status = $lines[-1]
$json = ($lines[0..($lines.Count - 2)] -join "`n")
Write-Host "HTTP $status $json"
if ($status -ne '200') { throw 'Reset refusé ou en échec.' }

if ($RestartMcp) {
    $rg = $values['AZURE_RESOURCE_GROUP']
    $app = az containerapp list -g $rg --query "[?contains(name,'mcp')].name | [0]" -o tsv
    if ($app) {
        $rev = az containerapp revision list -g $rg -n $app --query "[?properties.active].name | [0]" -o tsv
        az containerapp revision restart -g $rg -n $app --revision $rev | Out-Null
        Write-Host "Révision MCP redémarrée : $rev"
    }
}
Write-Host "Prêt : côté RH, « bonjour » puis une phrase libre, par exemple « Déclare l'arrivée de Jordan Martin le 5 janvier en Comptabilité »."
