// Registre d'images des hosted agents (et du serveur MCP).
// - Démo : Basic, accès public, authentification Entra uniquement.
// - Isolé : Premium, accès public coupé, endpoint privé, export interdit. Le registre privé est pris en
//   charge pour les projets Foundry créés après le 25/06/2026 (Learn, « Hosted agent container registry
//   behind a private network »). Les builds ACR Tasks (azd remoteBuild, az acr build) restent autorisés
//   via le contournement réservé aux tâches ; sinon, construire depuis un agent situé dans le VNet.
param location string
param tags object
@minLength(5)
@maxLength(50)
param registryName string
param privateOnly bool = false
param logAnalyticsWorkspaceId string

resource registry 'Microsoft.ContainerRegistry/registries@2025-11-01' = {
  name: registryName
  location: location
  tags: tags
  sku: {
    name: privateOnly ? 'Premium' : 'Basic'
  }
  properties: {
    adminUserEnabled: false
    anonymousPullEnabled: false
    publicNetworkAccess: privateOnly ? 'Disabled' : 'Enabled'
    networkRuleBypassOptions: privateOnly ? 'None' : 'AzureServices'
    networkRuleBypassAllowedForTasks: privateOnly
    policies: privateOnly
      ? {
          exportPolicy: {
            status: 'disabled'
          }
          retentionPolicy: {
            days: 30
            status: 'enabled'
          }
        }
      : null
  }
}

// Seule version exposant categoryGroup (audit/allLogs) ; la version GA 2016-09-01 ne la gère pas.
#disable-next-line use-recent-api-versions
resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: registry
  properties: {
    workspaceId: logAnalyticsWorkspaceId
    logs: [
      {
        categoryGroup: 'audit'
        enabled: true
      }
    ]
    metrics: [
      {
        category: 'AllMetrics'
        enabled: true
      }
    ]
  }
}

output registryName string = registry.name
output registryId string = registry.id
output loginServer string = registry.properties.loginServer
