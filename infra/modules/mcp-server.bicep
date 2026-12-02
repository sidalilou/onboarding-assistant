// Serveur MCP de l'agent déclaratif Copilot sur Azure Container Apps (optionnel, deployMcpServer=true).
// - Environnement à profils de charge (Consumption) ; en mode isolé, intégré au sous-réseau snet-aca
//   (sortie par le spoke, donc par le pare-feu du hub si la route par défaut est posée).
// - Entrée publique par défaut : Microsoft 365 Copilot appelle le serveur depuis Internet, protégé par
//   OAuth Entra délégué (scope Tickets.Self). internalOnly=true la réserve au réseau (exposition alors
//   assurée par la passerelle d'entrée du client : Application Gateway/WAF ou Front Door).
// - Identité managée affectée par l'utilisateur : AcrPull, lecture du seul secret du pont (et du secret client
//   Work IQ en mode direct), Azure AI User sur le compte Foundry (appel /invocations de l'agent hébergé).
// - Mode Work IQ direct (workiqClientId) : pages /workiq/login et /workiq/callback (connexion déléguée).
// - Passerelle ITSM (itsmStorageAccountName) : le ticketing (bouchon) vit ici, état dans un compte de stockage Blob
//   (identité managée, clé partagée désactivée) ; l'agent hébergé l'appelle avec le jeton de son identité
//   (agentAppIds) et un en-tête utilisateur signé. Une seule réplique (anti-rejeu en mémoire).
param location string
param tags object
param environmentName string
param appName string
param logAnalyticsWorkspaceId string
@description('Sous-réseau délégué à Microsoft.App/environments. Vide = environnement non intégré au VNet.')
param infrastructureSubnetId string = ''
param internalOnly bool = false
@description('Image du serveur MCP (ex. <acr>.azurecr.io/onboarding-mcp:<tag>). Vide = image d\'attente publique.')
param image string = ''
param registryName string
param registryLoginServer string
param accountName string
@description('Application ID de l\'API protégée (API_CLIENT_ID).')
param apiClientId string = ''
@description('URL /invocations de l\'agent hébergé (pont Copilot). Vide = pont désactivé.')
param agentInvocationsUrl string = ''
param keyVaultName string = ''
param bridgeKeySecretName string = ''
param bridgeKeySecretUri string = ''
@description('Mode Work IQ direct : application Entra (client confidentiel) de la page de connexion. Vide = désactivé.')
param workiqClientId string = ''
param workiqSecretName string = ''
param workiqSecretUri string = ''
@description('Origines CORS autorisées, séparées par des virgules.')
param corsOrigins string = ''
@minValue(0)
param minReplicas int = 0
@description('Passerelle ITSM : compte de stockage du bouchon (créé ici). Vide = passerelle désactivée.')
param itsmStorageAccountName string = ''
@description('Accès réseau du stockage ITSM : SecuredByPerimeter (périmètre de sécurité réseau, accès des identités managées de l\'abonnement ; environnement public) ou Disabled (mode isolé, endpoint privé posé par le module réseau).')
@allowed([
  'SecuredByPerimeter'
  'Disabled'
])
param itsmStoragePublicNetworkAccess string = 'SecuredByPerimeter'
@description('Client ID (appid) des identités d\'agent autorisées à appeler les outils itsm_*, séparés par des virgules.')
param agentAppIds string = ''
@description('Object ID des identités d\'agent autorisées (contrôle supplémentaire, facultatif).')
param agentObjectIds string = ''
@description('Alias fictifs du pilote (même valeur que MOCK_USER_ALIASES de l\'agent).')
param userAliases string = ''
@description('Plages IP (CIDR) autorisées en entrée. Vide = pas de filtrage IP (authentification OAuth seule).')
param allowedIpRanges array = []

var roles = {
  acrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
  azureAiUser: '53ca6127-db72-4b80-b1b0-d745d6d5456d'
  keyVaultSecretsUser: '4633458b-17de-408a-b874-0445c86b69e6'
  storageBlobDataContributor: 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
}
var placeholder = empty(image)
var withBridge = !empty(bridgeKeySecretUri) && !empty(agentInvocationsUrl)
// La page de connexion Work IQ relaie le jeton par le pont : elle n'existe qu'avec lui.
var withWorkiq = withBridge && !empty(workiqClientId) && !empty(workiqSecretUri)
// La passerelle signe l'identité utilisateur avec une clé dérivée de celle du pont : elle n'existe qu'avec lui.
var withItsm = withBridge && !empty(itsmStorageAccountName)
var itsmContainer = 'itsm-mock'

resource itsmStorage 'Microsoft.Storage/storageAccounts@2025-06-01' = if (withItsm) {
  name: empty(itsmStorageAccountName) ? 'unused' : itsmStorageAccountName
  location: location
  tags: tags
  kind: 'StorageV2'
  sku: {
    name: 'Standard_LRS'
  }
  properties: {
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false
    defaultToOAuthAuthentication: true
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    publicNetworkAccess: itsmStoragePublicNetworkAccess
    networkAcls: {
      bypass: 'None'
      defaultAction: 'Deny'
    }
  }

  resource blob 'blobServices' = {
    name: 'default'

    resource container 'containers' = {
      name: itsmContainer
      properties: {
        publicAccess: 'None'
      }
    }
  }
}

// Environnement public : la stratégie des abonnements coupe l'accès public des comptes de stockage ; le périmètre de
// sécurité réseau (NSP) n'admet que les identités managées de l'abonnement (dont celle du serveur MCP).
var withPerimeter = withItsm && itsmStoragePublicNetworkAccess == 'SecuredByPerimeter'

resource perimeter 'Microsoft.Network/networkSecurityPerimeters@2024-07-01' = if (withPerimeter) {
  name: 'nsp-'
  location: location
  tags: tags

  resource profile 'profiles' = {
    name: 'itsm'
    location: location

    resource subscriptionRule 'accessRules' = {
      name: 'allow-subscription-mi'
      location: location
      properties: {
        direction: 'Inbound'
        subscriptions: [
          {
            id: subscription().id
          }
        ]
      }
    }
  }
}

resource perimeterAssociation 'Microsoft.Network/networkSecurityPerimeters/resourceAssociations@2024-07-01' = if (withPerimeter) {
  parent: perimeter
  name: 'itsm-storage'
  location: location
  properties: {
    accessMode: 'Enforced'
    privateLinkResource: {
      id: itsmStorage.id
    }
    profile: {
      id: perimeter::profile.id
    }
  }
}

resource itsmData 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (withItsm) {
  scope: itsmStorage::blob::container
  name: guid(itsmStorage.id, identity.id, roles.storageBlobDataContributor)
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.storageBlobDataContributor)
  }
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' = {
  name: 'id-${appName}'
  location: location
  tags: tags
}

resource registry 'Microsoft.ContainerRegistry/registries@2025-11-01' existing = {
  name: registryName
}

resource account 'Microsoft.CognitiveServices/accounts@2026-09-01' existing = {
  name: accountName
}

resource kv 'Microsoft.KeyVault/vaults@2026-02-01' existing = if (withBridge) {
  name: keyVaultName

  resource bridgeSecret 'secrets' existing = {
    name: bridgeKeySecretName
  }
}

resource workiqVault 'Microsoft.KeyVault/vaults@2026-02-01' existing = if (withWorkiq) {
  name: keyVaultName

  resource workiqSecret 'secrets' existing = {
    name: workiqSecretName
  }
}

resource workiqSecretUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (withWorkiq) {
  scope: workiqVault::workiqSecret
  name: guid(workiqVault::workiqSecret.id, identity.id, roles.keyVaultSecretsUser)
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.keyVaultSecretsUser)
  }
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: registry
  name: guid(registry.id, identity.id, roles.acrPull)
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPull)
  }
}

resource aiUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (withBridge) {
  scope: account
  name: guid(account.id, identity.id, roles.azureAiUser)
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.azureAiUser)
  }
}

resource secretUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (withBridge) {
  scope: kv::bridgeSecret
  name: guid(kv::bridgeSecret.id, identity.id, roles.keyVaultSecretsUser)
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.keyVaultSecretsUser)
  }
}

resource managedEnvironment 'Microsoft.App/managedEnvironments@2025-07-01' = {
  name: environmentName
  location: location
  tags: tags
  properties: {
    // Journaux envoyés par paramètre de diagnostic (pas de clé partagée Log Analytics).
    appLogsConfiguration: {
      destination: 'azure-monitor'
    }
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
    vnetConfiguration: empty(infrastructureSubnetId)
      ? null
      : {
          infrastructureSubnetId: infrastructureSubnetId
          internal: internalOnly
        }
    zoneRedundant: false
  }
}

// Seule version exposant categoryGroup (audit/allLogs) ; la version GA 2016-09-01 ne la gère pas.
#disable-next-line use-recent-api-versions
resource environmentDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: managedEnvironment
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

resource app 'Microsoft.App/containerApps@2025-07-01' = {
  name: appName
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identity.id}': {}
    }
  }
  properties: {
    environmentId: managedEnvironment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        // Environnement interne : « external » = joignable depuis le VNet et les réseaux raccordés (jamais Internet).
        // false limiterait l'accès aux applications du même environnement (l'Agent Host ne le joindrait pas).
        external: true
        targetPort: placeholder ? 80 : 8000
        transport: 'auto'
        allowInsecure: false
        ipSecurityRestrictions: [
          for (range, i) in allowedIpRanges: {
            name: 'allow-${i}'
            action: 'Allow'
            ipAddressRange: range
          }
        ]
      }
      registries: placeholder
        ? []
        : [
            {
              server: registryLoginServer
              identity: identity.id
            }
          ]
      secrets: concat(
        withBridge
          ? [
              {
                name: 'copilot-bridge-key'
                keyVaultUrl: bridgeKeySecretUri
                identity: identity.id
              }
            ]
          : [],
        withWorkiq
          ? [
              {
                name: 'workiq-client-secret'
                keyVaultUrl: workiqSecretUri
                identity: identity.id
              }
            ]
          : []
      )
    }
    template: {
      containers: [
        {
          name: 'mcp'
          image: placeholder ? 'mcr.microsoft.com/k8se/quickstart:latest' : image
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
          env: concat(
            [
              {
                name: 'TENANT_ID'
                value: tenant().tenantId
              }
              {
                name: 'API_CLIENT_ID'
                value: apiClientId
              }
              {
                name: 'RESOURCE_SERVER_URL'
                value: 'https://${appName}.${managedEnvironment.properties.defaultDomain}'
              }
              {
                name: 'CORS_ORIGINS'
                value: corsOrigins
              }
              {
                name: 'AZURE_CLIENT_ID'
                value: identity.properties.clientId
              }
              {
                // Mêmes alias fictifs que l'agent (MOCK_USER_ALIASES) : profils du pilote.
                name: 'MCP_USER_ALIASES'
                value: userAliases
              }
            ],
            withBridge
              ? [
                  {
                    name: 'AGENT_INVOCATIONS_URL'
                    value: agentInvocationsUrl
                  }
                  {
                    name: 'COPILOT_BRIDGE_KEY'
                    secretRef: 'copilot-bridge-key'
                  }
                ]
              : [],
            withWorkiq
              ? [
                  {
                    name: 'WORKIQ_CLIENT_ID'
                    value: workiqClientId
                  }
                  {
                    name: 'WORKIQ_CLIENT_SECRET'
                    secretRef: 'workiq-client-secret'
                  }
                ]
              : [],
            withItsm
              ? [
                  {
                    name: 'ITSM_BACKEND'
                    value: 'blob'
                  }
                  {
                    name: 'ITSM_STORAGE_BLOB_ENDPOINT'
                    value: itsmStorage!.properties.primaryEndpoints.blob
                  }
                  {
                    name: 'ITSM_STORAGE_CONTAINER'
                    value: itsmContainer
                  }
                  {
                    name: 'AGENT_APP_IDS'
                    value: agentAppIds
                  }
                  {
                    name: 'AGENT_OBJECT_IDS'
                    value: agentObjectIds
                  }
                ]
              : []
          )
        }
      ]
      scale: {
        minReplicas: minReplicas
        maxReplicas: withItsm ? 1 : 2
      }
    }
  }
  dependsOn: [
    acrPull
    secretUser
    workiqSecretUser
    itsmData
  ]
}

output appName string = app.name
output url string = 'https://${app.properties.configuration.ingress.fqdn}'
output defaultDomain string = managedEnvironment.properties.defaultDomain
output staticIp string = managedEnvironment.properties.staticIp
output principalId string = identity.properties.principalId
output itsmStorageAccountId string = withItsm ? itsmStorage.id : ''
