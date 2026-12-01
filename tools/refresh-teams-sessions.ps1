<#
.SYNOPSIS
  Après un `azd deploy`, ferme les sessions de l'agent hébergé restées sur une ancienne version.

.DESCRIPTION
  Une session hébergée (une par utilisateur Teams) reste attachée à la version de l'agent avec
  laquelle elle a été créée : sans cette étape, les conversations Teams ouvertes continuent
  d'exécuter l'ancien code. Les données du pilote (dossier, demandes, conversations) sont dans le
  stockage Foundry, pas dans la session : la supprimer ne perd rien. Le prochain message Teams
  recrée une session sur la dernière version.

  Seules les sessions utilisées récemment (-SinceHours) sont fermées : les anciennes sessions
  inactives (routines, essais) expirent d'elles-mêmes.
#>
[CmdletBinding(SupportsShouldProcess)]
param([string]$AgentName = 'onboarding-assistant', [int]$SinceHours = 48)

$ErrorActionPreference = 'Stop'
$env:AZURE_DEV_USER_AGENT = 'microsoft_foundry_skill'
$values = azd env get-values | ConvertFrom-StringData
$endpoint = ($values.AZURE_AI_PROJECT_ENDPOINT -replace '"', '')
$token = (az account get-access-token --resource https://ai.azure.com -o json | ConvertFrom-Json).accessToken
$headers = @{ Authorization = "Bearer $token" }
$agent = Invoke-RestMethod -Uri "$endpoint/agents/${AgentName}?api-version=v1" -Headers $headers
$latest = [string]$agent.versions.latest.version
$base = "$endpoint/agents/$AgentName/endpoint/sessions"

$sessions = @()
$after = $null
do {
    $page = Invoke-RestMethod -Headers $headers -Uri ("${base}?api-version=v1&limit=100" + $(if ($after) { "&after=$after" }))
    $sessions += $page.data
    $after = $page.last_id
} while ($page.has_more -and $after)

$since = [DateTimeOffset]::UtcNow.AddHours(-$SinceHours).ToUnixTimeSeconds()
# Une session « idle » reprendrait aussi sur son ancienne version au prochain message.
$stale = @($sessions | Where-Object {
        [string]$_.version_indicator.agent_version -ne $latest -and $_.last_accessed_at -ge $since })
foreach ($session in $stale) {
    if ($PSCmdlet.ShouldProcess($session.agent_session_id, "Supprimer (v$($session.version_indicator.agent_version))")) {
        Invoke-RestMethod -Method Delete -Headers $headers -Uri "$base/$($session.agent_session_id)?api-version=v1" | Out-Null
    }
}
Write-Host "Version active : $latest. Sessions lues : $($sessions.Count). Sessions récentes fermées : $($stale.Count)."
