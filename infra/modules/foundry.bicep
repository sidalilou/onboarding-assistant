// Compte Foundry (AIServices) + projet. Basic Agent Setup (pas de capability host BYO).
// Mode isolé : accès public coupé, endpoint privé (module private-endpoint) et injection VNet de
// l'Agent Host (sous-réseau délégué). L'injection n'est possible qu'à la création du compte.
param location string
param tags object
param accountName string
param projectName string
@description('true = accès public désactivé. La publication Teams/M365 demande alors une entrée HTTPS dédiée (cf. docs/securite/connectivite.md).')
param disablePublicNetworkAccess bool = false
@description('ID du sous-réseau délégué pour l\'injection VNet des hosted agents. Vide = pas d\'injection. Non modifiable après création du compte.')
param agentSubnetId string = ''
@description('Mode isolé : plages IP admises temporairement sur le point public (fenêtre de déploiement depuis un poste hors réseau). Vide = accès public coupé.')
param deploymentAllowedIpRanges array = []
param appInsightsName string
param logAnalyticsWorkspaceId string

resource account 'Microsoft.CognitiveServices/accounts@2026-09-01' = {
  name: accountName
  location: location
  tags: tags
  kind: 'AIServices'
  sku: {
    name: 'S0'
  }
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    allowProjectManagement: true
    customSubDomainName: accountName
    disableLocalAuth: true
    // « Enabled from selected IP addresses » : seules les plages listées passent, les endpoints privés restent.
    publicNetworkAccess: disablePublicNetworkAccess && empty(deploymentAllowedIpRanges) ? 'Disabled' : 'Enabled'
    networkAcls: {
      defaultAction: disablePublicNetworkAccess ? 'Deny' : 'Allow'
      // Services Azure de confiance (AI Search pour l'indexation intégrée) via identité managée.
      bypass: 'AzureServices'
      virtualNetworkRules: []
      ipRules: [for range in deploymentAllowedIpRanges: { value: range }]
    }
    networkInjections: empty(agentSubnetId) ? null : [
      {
        scenario: 'agent'
        subnetArmId: agentSubnetId
        useMicrosoftManagedNetwork: false
      }
    ]
  }
}

resource appInsights 'Microsoft.Insights/components@2020-02-02' existing = {
  name: appInsightsName
}

resource project 'Microsoft.CognitiveServices/accounts/projects@2026-09-01' = {
  parent: account
  name: projectName
  location: location
  tags: tags
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    displayName: projectName
    description: 'POC assistant d\'accueil des nouveaux arrivants'
  }
}

// Connexion App Insights pour la télémétrie des agents (traces Foundry).
resource appInsightsConnection 'Microsoft.CognitiveServices/accounts/projects/connections@2026-09-01' = {
  parent: project
  name: 'appinsights'
  properties: {
    category: 'AppInsights'
    target: appInsights.id
    authType: 'ApiKey'
    isSharedToAll: false
    credentials: {
      key: appInsights.properties.ConnectionString
    }
    metadata: {
      ApiType: 'Azure'
      ResourceId: appInsights.id
    }
  }
}

// Seule version exposant categoryGroup (audit/allLogs) ; la version GA 2016-09-01 ne la gère pas.
#disable-next-line use-recent-api-versions
resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: account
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

output accountId string = account.id
output accountName string = account.name
output projectName string = project.name
output projectId string = project.id
output projectPrincipalId string = project.identity.principalId
output projectEndpoint string = 'https://${accountName}.services.ai.azure.com/api/projects/${projectName}'
