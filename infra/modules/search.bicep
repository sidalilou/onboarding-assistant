// AI Search (base documentaire de l'agent). Optionnel : la démo publique peut réutiliser un service
// existant (AZURE_SEARCH_ENDPOINT). Accès RBAC uniquement ; endpoint privé en mode isolé.
// Le niveau gratuit ne prend pas en charge les endpoints privés : basic au minimum.
param location string
param tags object
param searchName string
@allowed([
  'basic'
  'standard'
])
param sku string = 'basic'
param privateOnly bool = false
param logAnalyticsWorkspaceId string

resource search 'Microsoft.Search/searchServices@2025-05-01' = {
  name: searchName
  location: location
  tags: tags
  sku: {
    name: sku
  }
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    replicaCount: 1
    partitionCount: 1
    hostingMode: 'Default'
    disableLocalAuth: true
    publicNetworkAccess: privateOnly ? 'disabled' : 'enabled'
    networkRuleSet: {
      bypass: 'AzureServices'
      ipRules: []
    }
  }
}

// Seule version exposant categoryGroup (audit/allLogs) ; la version GA 2016-09-01 ne la gère pas.
#disable-next-line use-recent-api-versions
resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: search
  properties: {
    workspaceId: logAnalyticsWorkspaceId
    logs: [
      {
        categoryGroup: 'allLogs'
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

output searchId string = search.id
output searchName string = search.name
output endpoint string = 'https://${search.name}.search.windows.net'
