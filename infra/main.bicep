// POC assistant d'accueil Teams — infrastructure Azure (Bicep + azd).
// Deux modes :
// - démo (défaut) : ressources publiques, authentification Entra uniquement ;
// - entreprise (enableNetworkIsolation=true) : spoke raccordé au hub du client, Foundry privé avec
//   injection VNet de l'Agent Host, endpoints privés, APIM interne, DNS privé, sortie par le pare-feu du hub.
// Validation uniquement : ne pas lancer `azd provision` sans accord explicite.
targetScope = 'subscription'

@minLength(1)
@maxLength(12)
@description('Nom d\'environnement azd (ex. dev). Sert au nommage poc-onb-<env>.')
param environmentName string

@description('Région Azure (doit proposer les hosted agents Foundry et le modèle choisi).')
param location string

@description('Object ID du déployeur (azd) pour les rôles de développement. Vide = aucun rôle.')
param principalId string = ''

@allowed([
  'User'
  'ServicePrincipal'
  'Group'
])
param principalType string = 'User'

@description('Object ID de l\'identité d\'agent Entra (connue après le premier `azd deploy`). Vide = aucun rôle runtime.')
param agentPrincipalId string = ''

// ---------- Modèle ----------
param modelDeploymentName string = 'gpt-6.2-sol'
param modelName string = 'gpt-6.2-sol'
param modelVersion string = '2026-11-17'
@allowed([
  'GlobalStandard'
  'DataZoneStandard'
  'Standard'
])
param modelSkuName string = 'GlobalStandard'
@minValue(1)
@description('Capacité en milliers de jetons/minute.')
param modelCapacity int = 10

// ---------- API de ticketing ----------
@description('URL de l\'API de ticketing vue par l\'agent en phase 1 (sans APIM).')
param ticketingApiBaseUrl string = 'http://127.0.0.1:8080'

// ---------- Options ----------
@description('Déployer un Key Vault (forcé si APIM ou isolation réseau).')
param deployKeyVault bool = false
@minValue(7)
@maxValue(90)
@description('Rétention de suppression réversible du Key Vault (non modifiable après création).')
param keyVaultSoftDeleteRetentionInDays int = 7
@description('Stocker la clé du pont Copilot dans le Key Vault (secret copilot-bridge-key).')
param storeCopilotBridgeKeyInVault bool = false
@secure()
@description('Clé HMAC du pont Copilot (64 caractères hexadécimaux), utilisée si storeCopilotBridgeKeyInVault=true.')
param copilotBridgeKey string = ''
@description('Work IQ direct : stocker le secret client de l\'application Entra dans le Key Vault (workiq-client-secret).')
param storeWorkiqClientSecretInVault bool = false
@secure()
@description('Secret client de l\'application Entra Work IQ, utilisé si storeWorkiqClientSecretInVault=true.')
param workiqClientSecret string = ''
@description('Work IQ direct : Application (client) ID de l\'application Entra déléguée (WorkIQAgent.Ask, McpServers.Calendar.All, McpServers.Mail.All).')
param workiqClientId string = ''
@description('Work IQ direct : URL de la page de connexion quand le serveur MCP n\'est pas déployé par ce gabarit.')
param workiqAuthBaseUrl string = ''

@description('Déployer un service AI Search (base documentaire). Sinon, aiSearchEndpoint est repris tel quel.')
param deploySearch bool = false
@allowed([
  'basic'
  'standard'
])
param searchSku string = 'basic'
@description('Point de terminaison AI Search existant, réutilisé quand deploySearch=false.')
param aiSearchEndpoint string = ''

// ---------- Réseau d'entreprise ----------
@description('Isolation réseau (spoke, injection de l\'Agent Host, endpoints privés). Décision à prendre AVANT la première création du compte Foundry.')
param enableNetworkIsolation bool = false
@description('ID d\'un VNet spoke fourni par la landing zone. Vide = le spoke est créé ici.')
param existingVnetResourceId string = ''
param vnetAddressPrefix string = '10.150.0.0/22'
@description('Sous-réseau délégué à l\'Agent Host (/27 minimum, /24 conseillé, un seul compte Foundry).')
param agentSubnetPrefix string = '10.150.0.0/24'
@description('Sous-réseau des endpoints privés (hors 192.168.0.0/24, plage interne des hosted agents).')
param privateEndpointSubnetPrefix string = '10.150.1.0/26'
param apimSubnetPrefix string = '10.150.1.64/27'
param acaSubnetPrefix string = '10.150.2.0/27'
@description('ID du VNet hub du client (appairage spoke vers hub). Vide = pas d\'appairage.')
param hubVnetResourceId string = ''
@description('IP privée du pare-feu du hub (route par défaut). Vide = pas de route forcée.')
param hubFirewallPrivateIp string = ''
@description('Utiliser la passerelle VPN/ExpressRoute du hub (transit de passerelle autorisé côté hub).')
param useHubGateway bool = false
@description('Serveurs DNS du spoke (résolveur DNS privé ou proxy DNS du pare-feu). Vide = DNS Azure.')
param dnsServers array = []
@allowed([
  'create'
  'existing'
  'policy'
])
@description('create = zones privatelink créées ici ; existing = zones centrales du hub ; policy = enregistrements posés par Azure Policy.')
param privateDnsZonesMode string = 'create'
@description('ID du groupe de ressources des zones DNS privées centrales (mode existing).')
param existingPrivateDnsZonesResourceGroupId string = ''
@description('Fenêtre de déploiement hors réseau : IP publique (ou CIDR) admise temporairement sur le compte Foundry. Vide en exploitation.')
param deploymentAllowedIp string = ''
@description('VNets supplémentaires à lier aux zones créées (ex. VNet du résolveur DNS du hub).')
param privateDnsZoneLinkVnetIds array = []

// ---------- APIM (phase 2, désactivé par défaut) ----------
param deployApim bool = false
@allowed([
  'Developer'
  'Premium'
  'BasicV2'
  'StandardV2'
])
@description('En mode isolé, Developer ou Premium (injection VNet interne).')
param apimSku string = 'Developer'
param apimPublisherEmail string = 'admin@example.invalid'
param apimPublisherName string = 'POC'
@description('URL HTTPS de l\'API de ticketing joignable depuis APIM (phase 2).')
param apimBackendUrl string = 'https://ticketing.example.invalid'
@description('Audience (Application ID URI) attendue dans le jeton de l\'identité d\'agent.')
param apimJwtAudience string = 'api://poc-onb-ticketing'
@description('Identifiants (appid/azp) des identités d\'agent autorisées.')
param apimAllowedClientAppIds array = []
@description('Audience du jeton Entra que la passerelle présente à l\'API sur site (ADR-004).')
param apimBackendAudience string = 'api://poc-onb-ticketing-backend'
@secure()
@description('Clé HMAC (base64, >= 32 octets) signant les en-têtes d\'identité. Fournie via APIM_GATEWAY_HMAC_KEY ; obligatoire si deployApim=true.')
param apimGatewayHmacKey string = ''
@description('Point d\'activité de l\'agent publié (ressource Bot). Renseigné = API d\'entrée Bot Service sur APIM.')
param apimBotIngressBackendUrl string = ''
@description('Microsoft App ID du bot publié (audience du jeton Bot Framework).')
param apimBotAppId string = ''

// ---------- Serveur MCP (agent déclaratif Copilot, optionnel) ----------
param deployMcpServer bool = false
@description('Image du serveur MCP dans l\'ACR. Vide = image d\'attente (premier provisionnement).')
param mcpServerImage string = ''
@description('Application ID de l\'API protégée par le serveur MCP.')
param mcpApiClientId string = ''
@description('URL /invocations de l\'agent hébergé (pont Copilot).')
param mcpAgentInvocationsUrl string = ''
@description('true = entrée réservée au réseau (exposition par la passerelle d\'entrée du client).')
param mcpInternalOnly bool = false
param mcpCorsOrigins string = ''
@description('Plages IP autorisées en entrée du serveur MCP (CIDR). Vide = pas de filtrage IP.')
param mcpAllowedIpRanges array = []
@description('Passerelle ITSM sur le serveur MCP (ADR-006) : compte de stockage de l\'état (endpoint privé blob en mode isolé).')
param deployItsmGateway bool = false
@description('Alias fictifs du pilote, repris par le serveur MCP (MOCK_USER_ALIASES).')
param mcpUserAliases string = ''
@description('Client ID de l\'identité d\'agent (connu après le premier déploiement), autorisée sur les outils itsm_*.')
param agentClientId string = ''

param tags object = {}

var prefix = 'poc-onb-${environmentName}'
var suffix = take(uniqueString(subscription().id, environmentName, location), 6)
var allTags = union(tags, {
  'azd-env-name': environmentName
  workload: 'poc-onb'
})
var isolated = enableNetworkIsolation
var needKeyVault = deployKeyVault || deployApim || isolated
var rgId = '${subscription().id}/resourceGroups/rg-${prefix}'
// Noms calculés ici (et non lus en sortie de module) : What-If reste précis.
var accountName = '${prefix}-ais-${suffix}'
var projectName = '${prefix}-proj'
var registryName = replace('cr${prefix}${suffix}', '-', '')
var keyVaultName = take('kv-poc-onb-${environmentName}-${suffix}', 24)
var searchName = 'srch-${prefix}-${suffix}'
var itsmGateway = deployMcpServer && deployItsmGateway
var blobDnsZone = 'privatelink.blob.${environment().suffixes.storage}'
var itsmStorageName = take(replace('st${prefix}${suffix}', '-', ''), 24)
var appInsightsName = 'appi-${prefix}'
var apimName = 'apim-${prefix}-${suffix}'
var storeBridgeKey = needKeyVault && storeCopilotBridgeKeyInVault
var bridgeKeySecretName = storeBridgeKey ? 'copilot-bridge-key' : ''
var bridgeKeySecretUri = storeBridgeKey
  ? 'https://${keyVaultName}${environment().suffixes.keyvaultDns}/secrets/${bridgeKeySecretName}'
  : ''
var storeWorkiqSecret = needKeyVault && storeWorkiqClientSecretInVault
var workiqSecretName = storeWorkiqSecret ? 'workiq-client-secret' : ''
var workiqSecretUri = storeWorkiqSecret
  ? 'https://${keyVaultName}${environment().suffixes.keyvaultDns}/secrets/${workiqSecretName}'
  : ''
var dnsZoneNames = concat(
  [
    'privatelink.cognitiveservices.azure.com'
    'privatelink.openai.azure.com'
    'privatelink.services.ai.azure.com'
    'privatelink.azurecr.io'
    'privatelink.vaultcore.azure.net'
  ],
  deploySearch ? ['privatelink.search.windows.net'] : [],
  itsmGateway ? [blobDnsZone] : []
)
var dnsZoneRgId = privateDnsZonesMode == 'create' ? rgId : existingPrivateDnsZonesResourceGroupId
var dnsZoneIds = toObject(
  dnsZoneNames,
  z => z,
  z => privateDnsZonesMode == 'policy' ? '' : '${dnsZoneRgId}/providers/Microsoft.Network/privateDnsZones/${z}'
)

resource rg 'Microsoft.Resources/resourceGroups@2025-04-01' = {
  name: 'rg-${prefix}'
  location: location
  tags: allTags
}

module monitoring 'modules/monitoring.bicep' = {
  scope: rg
  name: 'monitoring'
  params: {
    location: location
    tags: allTags
    logAnalyticsName: 'log-${prefix}'
    appInsightsName: appInsightsName
  }
}

resource appInsights 'Microsoft.Insights/components@2020-02-02' existing = {
  scope: rg
  name: appInsightsName
}

module network 'modules/network.bicep' = if (isolated) {
  scope: rg
  name: 'network'
  params: {
    location: location
    tags: allTags
    vnetName: 'vnet-${prefix}'
    existingVnetResourceId: existingVnetResourceId
    vnetAddressPrefixes: [
      vnetAddressPrefix
    ]
    agentSubnetPrefix: agentSubnetPrefix
    privateEndpointSubnetPrefix: privateEndpointSubnetPrefix
    apimSubnetPrefix: apimSubnetPrefix
    deployApimSubnet: deployApim
    acaSubnetPrefix: acaSubnetPrefix
    deployAcaSubnet: deployMcpServer
    acaIngressSourcePrefix: mcpInternalOnly ? 'VirtualNetwork' : 'Internet'
    dnsServers: dnsServers
    hubVnetResourceId: hubVnetResourceId
    hubFirewallPrivateIp: hubFirewallPrivateIp
    useHubGateway: useHubGateway
  }
}

module privateDns 'modules/private-dns.bicep' = if (isolated && privateDnsZonesMode == 'create') {
  scope: rg
  name: 'private-dns'
  params: {
    tags: allTags
    zoneNames: dnsZoneNames
    vnetIds: concat([network!.outputs.vnetId], privateDnsZoneLinkVnetIds)
  }
}

module foundry 'modules/foundry.bicep' = {
  scope: rg
  name: 'foundry'
  params: {
    location: location
    tags: allTags
    accountName: accountName
    projectName: projectName
    disablePublicNetworkAccess: isolated
    agentSubnetId: isolated ? network!.outputs.agentSubnetId : ''
    deploymentAllowedIpRanges: isolated && !empty(deploymentAllowedIp) ? [deploymentAllowedIp] : []
    appInsightsName: appInsightsName
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsId
  }
}

module model 'modules/model-deployment.bicep' = {
  scope: rg
  name: 'model-deployment'
  params: {
    accountName: accountName
    deploymentName: modelDeploymentName
    modelName: modelName
    modelVersion: modelVersion
    skuName: modelSkuName
    capacity: modelCapacity
  }
  dependsOn: [
    foundry
  ]
}

module acr 'modules/acr.bicep' = {
  scope: rg
  name: 'acr'
  params: {
    location: location
    tags: allTags
    registryName: registryName
    privateOnly: isolated
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsId
  }
}

module acrConnection 'modules/acr-connection.bicep' = {
  scope: rg
  name: 'acr-connection'
  params: {
    accountName: accountName
    projectName: projectName
    connectionName: 'acr-${suffix}'
    registryId: acr.outputs.registryId
    loginServer: acr.outputs.loginServer
    projectPrincipalId: foundry.outputs.projectPrincipalId
  }
}

module keyVault 'modules/keyvault.bicep' = if (needKeyVault) {
  scope: rg
  name: 'keyvault'
  params: {
    location: location
    tags: allTags
    keyVaultName: keyVaultName
    privateOnly: isolated
    softDeleteRetentionInDays: keyVaultSoftDeleteRetentionInDays
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsId
    storeCopilotBridgeKey: storeBridgeKey
    copilotBridgeKey: copilotBridgeKey
    storeWorkiqClientSecret: storeWorkiqSecret
    workiqClientSecret: workiqClientSecret
  }
}

module search 'modules/search.bicep' = if (deploySearch) {
  scope: rg
  name: 'search'
  params: {
    location: location
    tags: allTags
    searchName: searchName
    sku: searchSku
    privateOnly: isolated
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsId
  }
}

// ---------- Endpoints privés (mode isolé) ----------
var peTargets = concat(
  [
    {
      key: 'ais'
      id: '${rgId}/providers/Microsoft.CognitiveServices/accounts/${accountName}'
      groupId: 'account'
      zones: [
        'privatelink.cognitiveservices.azure.com'
        'privatelink.openai.azure.com'
        'privatelink.services.ai.azure.com'
      ]
    }
    {
      key: 'acr'
      id: '${rgId}/providers/Microsoft.ContainerRegistry/registries/${registryName}'
      groupId: 'registry'
      zones: [
        'privatelink.azurecr.io'
      ]
    }
    {
      key: 'kv'
      id: '${rgId}/providers/Microsoft.KeyVault/vaults/${keyVaultName}'
      groupId: 'vault'
      zones: [
        'privatelink.vaultcore.azure.net'
      ]
    }
  ],
  deploySearch
    ? [
        {
          key: 'srch'
          id: '${rgId}/providers/Microsoft.Search/searchServices/${searchName}'
          groupId: 'searchService'
          zones: [
            'privatelink.search.windows.net'
          ]
        }
      ]
    : []
)

module privateEndpoints 'modules/private-endpoint.bicep' = [
  for target in peTargets: if (isolated) {
    scope: rg
    name: 'pe-${target.key}'
    params: {
      location: location
      tags: allTags
      name: 'pe-${prefix}-${target.key}'
      subnetId: network!.outputs.privateEndpointSubnetId
      targetResourceId: target.id
      groupId: target.groupId
      dnsZoneIds: map(target.zones, z => dnsZoneIds[z])
    }
    dependsOn: [
      foundry
      acr
      keyVault
      search
      privateDns
    ]
  }
]

module rbac 'modules/identity-rbac.bicep' = {
  scope: rg
  name: 'identity-rbac'
  params: {
    accountName: accountName
    registryName: registryName
    projectPrincipalId: foundry.outputs.projectPrincipalId
    projectResourceId: '${rgId}/providers/Microsoft.CognitiveServices/accounts/${accountName}/projects/${projectName}'
    principalId: principalId
    principalType: principalType
    agentPrincipalId: agentPrincipalId
    searchName: deploySearch ? searchName : ''
    keyVaultName: needKeyVault ? keyVaultName : ''
    bridgeKeySecretName: bridgeKeySecretName
    workiqSecretName: workiqSecretName
  }
  dependsOn: [
    acr
    keyVault
    search
  ]
}

module apim 'modules/apim.bicep' = if (deployApim) {
  scope: rg
  name: 'apim'
  params: {
    location: location
    tags: allTags
    apimName: apimName
    sku: apimSku
    publisherEmail: apimPublisherEmail
    publisherName: apimPublisherName
    backendUrl: apimBackendUrl
    jwtAudience: apimJwtAudience
    allowedClientAppIds: apimAllowedClientAppIds
    backendAudience: apimBackendAudience
    gatewayHmacKey: apimGatewayHmacKey
    appInsightsName: appInsightsName
    keyVaultName: keyVaultName
    keyVaultUri: keyVault!.outputs.keyVaultUri
    subnetId: isolated ? network!.outputs.apimSubnetId : ''
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsId
    botIngressBackendUrl: apimBotIngressBackendUrl
    botAppId: apimBotAppId
  }
  dependsOn: [
    privateEndpoints
  ]
}

// APIM interne : le nom de la passerelle se résout vers son IP privée dans le spoke (et les VNets liés).
module apimDns 'modules/private-dns-records.bicep' = if (deployApim && isolated) {
  scope: rg
  name: 'apim-dns'
  params: {
    tags: allTags
    zoneName: '${apimName}.azure-api.net'
    recordNames: [
      '@'
    ]
    ipAddress: apim!.outputs.privateIpAddress
    vnetIds: concat([network!.outputs.vnetId], privateDnsZoneLinkVnetIds)
  }
}

module mcpServer 'modules/mcp-server.bicep' = if (deployMcpServer) {
  scope: rg
  name: 'mcp-server'
  params: {
    location: location
    tags: allTags
    environmentName: 'cae-${prefix}'
    appName: 'ca-mcp-${environmentName}'
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsId
    infrastructureSubnetId: isolated ? network!.outputs.acaSubnetId : ''
    internalOnly: isolated && mcpInternalOnly
    image: mcpServerImage
    registryName: registryName
    registryLoginServer: acr.outputs.loginServer
    accountName: accountName
    apiClientId: mcpApiClientId
    agentInvocationsUrl: mcpAgentInvocationsUrl
    keyVaultName: needKeyVault ? keyVaultName : ''
    bridgeKeySecretName: bridgeKeySecretName
    bridgeKeySecretUri: bridgeKeySecretUri
    workiqClientId: workiqClientId
    workiqSecretName: workiqSecretName
    workiqSecretUri: workiqSecretUri
    corsOrigins: mcpCorsOrigins
    allowedIpRanges: mcpAllowedIpRanges
    itsmStorageAccountName: itsmGateway ? itsmStorageName : ''
    // La stratégie de l'abonnement impose publicNetworkAccess=Disabled : endpoint privé en mode isolé,
    // périmètre de sécurité réseau sinon.
    itsmStoragePublicNetworkAccess: isolated ? 'Disabled' : 'SecuredByPerimeter'
    agentAppIds: agentClientId
    agentObjectIds: agentPrincipalId
    userAliases: mcpUserAliases
  }
  dependsOn: [
    foundry
    keyVault
    privateEndpoints
  ]
}

module mcpDns 'modules/private-dns-records.bicep' = if (deployMcpServer && isolated && mcpInternalOnly) {
  scope: rg
  name: 'mcp-dns'
  params: {
    tags: allTags
    // Domaine attribué par la plateforme à l'environnement : connu seulement au déploiement.
    #disable-next-line what-if-short-circuiting
    zoneName: mcpServer!.outputs.defaultDomain
    recordNames: [
      '*'
      '@'
    ]
    ipAddress: mcpServer!.outputs.staticIp
    vnetIds: concat([network!.outputs.vnetId], privateDnsZoneLinkVnetIds)
  }
}

// Stockage de la passerelle ITSM (créé par le module MCP) : endpoint privé blob en mode isolé.
module itsmStoragePe 'modules/private-endpoint.bicep' = if (itsmGateway && isolated) {
  scope: rg
  name: 'pe-itsm'
  params: {
    location: location
    tags: allTags
    name: 'pe-${prefix}-itsm'
    subnetId: network!.outputs.privateEndpointSubnetId
    targetResourceId: '${rgId}/providers/Microsoft.Storage/storageAccounts/${itsmStorageName}'
    groupId: 'blob'
    dnsZoneIds: [
      dnsZoneIds[blobDnsZone]
    ]
  }
  dependsOn: [
    mcpServer
    privateDns
  ]
}

// ---------- Outputs (variables d'environnement azd) ----------
output AZURE_LOCATION string = location
output AZURE_TENANT_ID string = tenant().tenantId
output AZURE_RESOURCE_GROUP string = rg.name
output AZURE_AI_ACCOUNT_NAME string = foundry.outputs.accountName
output AZURE_AI_PROJECT_NAME string = foundry.outputs.projectName
output AZURE_AI_PROJECT_ENDPOINT string = foundry.outputs.projectEndpoint
output FOUNDRY_PROJECT_ENDPOINT string = foundry.outputs.projectEndpoint
output AZURE_AI_PROJECT_ID string = foundry.outputs.projectId
output MODEL_DEPLOYMENT_NAME string = model.outputs.deploymentName
output AZURE_AI_MODEL_DEPLOYMENT_NAME string = model.outputs.deploymentName
output AZURE_CONTAINER_REGISTRY_NAME string = acr.outputs.registryName
output AZURE_CONTAINER_REGISTRY_ENDPOINT string = acr.outputs.loginServer
output AZURE_CONTAINER_REGISTRY_RESOURCE_ID string = acr.outputs.registryId
output AZURE_AI_PROJECT_ACR_CONNECTION_NAME string = acrConnection.outputs.connectionName
output AZURE_APPLICATION_INSIGHTS_RESOURCE_ID string = monitoring.outputs.appInsightsId
output AZURE_LOG_ANALYTICS_WORKSPACE_RESOURCE_ID string = monitoring.outputs.logAnalyticsId
// Chaîne d'ingestion (pas un jeton d'accès) : contrat existant pour l'exécution locale.
output APPLICATIONINSIGHTS_CONNECTION_STRING string = appInsights.properties.ConnectionString
output TICKETING_API_BASE_URL string = deployApim ? apim!.outputs.apiBaseUrl : ticketingApiBaseUrl
output EXPECTED_TENANT_ID string = tenant().tenantId
output APIM_GATEWAY_URL string = deployApim ? apim!.outputs.gatewayUrl : ''
output APIM_BOT_MESSAGING_ENDPOINT string = deployApim ? apim!.outputs.botMessagingEndpoint : ''
output AZURE_KEY_VAULT_NAME string = needKeyVault ? keyVault!.outputs.keyVaultName : ''
output COPILOT_BRIDGE_KEY_SECRET_URI string = bridgeKeySecretUri
output AZURE_SEARCH_ENDPOINT string = deploySearch ? search!.outputs.endpoint : aiSearchEndpoint
output AZURE_VNET_ID string = isolated ? network!.outputs.vnetId : ''
output MCP_SERVER_URL string = deployMcpServer ? '${mcpServer!.outputs.url}/mcp' : ''
output ITSM_STORAGE_ACCOUNT_ID string = itsmGateway ? mcpServer!.outputs.itsmStorageAccountId : ''
// Mode Work IQ direct (WORKIQ_MODE=direct) : page de connexion hébergée par le serveur MCP, secret dans Key Vault.
output WORKIQ_AUTH_BASE_URL string = deployMcpServer && !empty(workiqClientId) ? mcpServer!.outputs.url : workiqAuthBaseUrl
output WORKIQ_CLIENT_ID string = workiqClientId
output WORKIQ_CLIENT_SECRET_SECRET_URI string = workiqSecretUri
