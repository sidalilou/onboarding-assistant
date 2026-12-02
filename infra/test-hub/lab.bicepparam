// TEST — paramètres du hub simulé. Deuxième passe : SPOKE_VNET_ID et SPOKE_ACA_ENVIRONMENT_ID (sorties azd).
using 'main.bicep'

param name = 'lab'
param location = readEnvironmentVariable('AZURE_LOCATION', 'swedencentral')
param siteImage = readEnvironmentVariable('SITE_ITSM_IMAGE', '')
param spokeVnetId = readEnvironmentVariable('SPOKE_VNET_ID', '')
param spokeAcaEnvironmentId = readEnvironmentVariable('SPOKE_ACA_ENVIRONMENT_ID', '')
param probeTargets = json(readEnvironmentVariable('NETPROBE_TARGETS', '[]'))

// Liste d'autorisation HTTPS du spoke (agent, serveur MCP). Tout le reste est refusé et journalisé.
param allowedFqdns = [
  // Entra ID (jetons des identités managées, de l'identité d'agent et des utilisateurs)
  'login.microsoftonline.com'
  '*.login.microsoftonline.com'
  'login.microsoft.com'
  '*.login.microsoft.com'
  '*.identity.azure.net'
  // Bot Service / Teams (réponses de l'agent, vérification des jetons Bot Framework)
  'login.botframework.com'
  'api.botframework.com'
  'smba.trafficmanager.net'
  // Azure Monitor (OpenTelemetry vers Application Insights)
  '*.in.applicationinsights.azure.com'
  '*.livediagnostics.monitor.azure.com'
  'settings.sdk.monitor.azure.com'
  'dc.services.visualstudio.com'
  // Images Microsoft et plateforme Container Apps en UDR (Learn « use-azure-firewall »)
  'mcr.microsoft.com'
  '*.data.mcr.microsoft.com'
  'packages.aks.azure.com'
  'acs-mirror.azureedge.net'
  // Métriques et journaux des nœuds Container Apps (refus observés dans AZFWApplicationRule sans ces entrées)
  '*.prod.warm.ingest.monitor.core.windows.net'
  'gcs.prod.monitoring.core.windows.net'
  '*.prod.microsoftmetrics.com'
  // Work IQ direct et Agent 365
  'workiq.svc.cloud.microsoft'
  'agent365.svc.cloud.microsoft'
  'graph.microsoft.com'
]
param spokeFoundryAccountName = readEnvironmentVariable('SPOKE_FOUNDRY_ACCOUNT_NAME', '')
