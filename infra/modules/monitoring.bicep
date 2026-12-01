param location string
param tags object
param logAnalyticsName string
param appInsightsName string
@description('Rétention minimale pour limiter les coûts du POC.')
param retentionInDays int = 30

resource law 'Microsoft.OperationalInsights/workspaces@2025-07-01' = {
  name: logAnalyticsName
  location: location
  tags: tags
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: retentionInDays
    workspaceCapping: {
      dailyQuotaGb: 1
    }
    features: {
      // Lecture des journaux soumise aux droits RBAC sur chaque ressource.
      enableLogAccessUsingOnlyResourcePermissions: true
    }
  }
}

// Ingestion par chaîne de connexion conservée : la plateforme Foundry injecte
// APPLICATIONINSIGHTS_CONNECTION_STRING dans les hosted agents.
resource appi 'Microsoft.Insights/components@2020-02-02' = {
  name: appInsightsName
  location: location
  tags: tags
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: law.id
    DisableLocalAuth: false
  }
}

output logAnalyticsId string = law.id
output appInsightsId string = appi.id
output appInsightsName string = appi.name
