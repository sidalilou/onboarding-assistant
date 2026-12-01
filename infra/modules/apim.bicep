// APIM phase 2 (ADR-003) : façade unique devant l'API de ticketing sur site.
// N'expose QUE les 6 opérations de specs/agent-tools.openapi.json.
// Désactivé par défaut (main.bicep : deployApim=false). Ne jamais déployer sans validation explicite.
// Mode isolé : injection VNet interne (Developer ou Premium), passerelle joignable uniquement par
// son IP privée ; sortie vers l'API sur site par le hub du client.
// Option : API d'entrée Bot Service (/bot/messages) devant le point d'activité de l'agent quand le
// compte Foundry est privé (jeton Bot Framework validé avant tout relais).

param location string
param tags object
param apimName string
@allowed([
  'Developer'
  'Premium'
  'BasicV2'
  'StandardV2'
])
param sku string
param publisherEmail string
param publisherName string
@description('URL HTTPS de l\'API sur site joignable depuis APIM (voir docs/securite/connectivite.md).')
param backendUrl string
param jwtAudience string
param allowedClientAppIds array
param backendAudience string
@secure()
param gatewayHmacKey string
param appInsightsName string
param keyVaultName string
param keyVaultUri string
@description('Sous-réseau APIM (injection VNet interne). Vide = passerelle publique.')
param subnetId string = ''
param logAnalyticsWorkspaceId string
@description('Date d\'expiration du secret HMAC (epoch), renouvelée à chaque provisionnement.')
param secretExpiry int = dateTimeToEpoch(dateTimeAdd(utcNow(), 'P1Y'))
@description('Point de terminaison d\'activité de l\'agent publié (lu sur la ressource Bot Service). Vide = pas d\'API d\'entrée Bot.')
param botIngressBackendUrl string = ''
@description('Microsoft App ID du bot (audience du jeton Bot Framework).')
param botAppId string = ''

var keyVaultSecretsUserRoleId = '4633458b-17de-408a-b874-0445c86b69e6'

var withBotIngress = !empty(botIngressBackendUrl) && !empty(botAppId)

resource appInsights 'Microsoft.Insights/components@2020-02-02' existing = {
  name: appInsightsName
}

resource kv 'Microsoft.KeyVault/vaults@2026-02-01' existing = {
  name: keyVaultName
}

resource hmacSecret 'Microsoft.KeyVault/vaults/secrets@2026-02-01' = {
  parent: kv
  name: 'apim-gateway-hmac-key'
  properties: {
    value: gatewayHmacKey
    contentType: 'base64'
    attributes: {
      enabled: true
      exp: secretExpiry
    }
  }
}

resource apim 'Microsoft.ApiManagement/service@2024-05-01' = {
  name: apimName
  location: location
  tags: tags
  sku: {
    name: sku
    capacity: 1
  }
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    publisherEmail: publisherEmail
    publisherName: publisherName
    // Refuse les versions anciennes de l'API de gestion (outils non à jour).
    apiVersionConstraint: {
      minApiVersion: '2021-08-01'
    }
    virtualNetworkType: empty(subnetId) ? 'None' : 'Internal'
    virtualNetworkConfiguration: empty(subnetId)
      ? null
      : {
          subnetResourceId: subnetId
        }
    customProperties: {
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Protocols.Tls10': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Protocols.Tls11': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Backend.Protocols.Tls10': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Backend.Protocols.Tls11': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Backend.Protocols.Ssl30': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Protocols.Ssl30': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Protocols.Server.Http2': 'True'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Ciphers.TripleDes168': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Ciphers.TLS_RSA_WITH_AES_128_CBC_SHA': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Ciphers.TLS_RSA_WITH_AES_256_CBC_SHA': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Ciphers.TLS_RSA_WITH_AES_128_CBC_SHA256': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Ciphers.TLS_ECDHE_RSA_WITH_AES_256_CBC_SHA': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Ciphers.TLS_RSA_WITH_AES_256_CBC_SHA256': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Ciphers.TLS_ECDHE_RSA_WITH_AES_128_CBC_SHA': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Ciphers.TLS_RSA_WITH_AES_128_GCM_SHA256': 'False'
    }
  }
}

resource kvRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(kv.id, apim.id, keyVaultSecretsUserRoleId)
  scope: kv
  properties: {
    principalId: apim.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', keyVaultSecretsUserRoleId)
  }
}

// ---------- Named values ----------
resource nvTenant 'Microsoft.ApiManagement/service/namedValues@2024-05-01' = {
  parent: apim
  name: 'tenant-id'
  properties: {
    displayName: 'tenant-id'
    value: tenant().tenantId
  }
}

resource nvAudience 'Microsoft.ApiManagement/service/namedValues@2024-05-01' = {
  parent: apim
  name: 'jwt-audience'
  properties: {
    displayName: 'jwt-audience'
    value: jwtAudience
  }
}

resource nvAllowed 'Microsoft.ApiManagement/service/namedValues@2024-05-01' = {
  parent: apim
  name: 'allowed-client-app-ids'
  properties: {
    displayName: 'allowed-client-app-ids'
    // Valeur non vide obligatoire : un GUID nul ne correspond à aucun appelant (tout est refusé).
    value: empty(allowedClientAppIds) ? '00000000-0000-0000-0000-000000000000' : join(allowedClientAppIds, ',')
  }
}

resource nvBackendAudience 'Microsoft.ApiManagement/service/namedValues@2024-05-01' = {
  parent: apim
  name: 'backend-token-audience'
  properties: {
    displayName: 'backend-token-audience'
    value: backendAudience
  }
}

resource nvHmac 'Microsoft.ApiManagement/service/namedValues@2024-05-01' = {
  parent: apim
  name: 'gateway-hmac-key'
  properties: {
    displayName: 'gateway-hmac-key'
    secret: true
    keyVault: {
      secretIdentifier: '${keyVaultUri}secrets/${hmacSecret.name}'
    }
  }
  dependsOn: [
    kvRole
  ]
}

// ---------- Observabilité sans PII ----------
resource logger 'Microsoft.ApiManagement/service/loggers@2024-05-01' = {
  parent: apim
  name: 'appinsights'
  properties: {
    loggerType: 'applicationInsights'
    resourceId: appInsights.id
    credentials: {
      instrumentationKey: appInsights.properties.InstrumentationKey
    }
  }
}

// ---------- API ----------
resource api 'Microsoft.ApiManagement/service/apis@2024-05-01' = {
  parent: apim
  name: 'ticketing-collaborator'
  properties: {
    displayName: 'POC ticketing - collaborator tools'
    description: 'Six opérations collaborateur exposées à l\'identité d\'agent ; opérations support absentes.'
    path: 'ticketing'
    protocols: [
      'https'
    ]
    serviceUrl: backendUrl
    subscriptionRequired: false // l'authentification repose sur validate-jwt (identité d'agent)
    apiType: 'http'
  }
}

resource apiPolicy 'Microsoft.ApiManagement/service/apis/policies@2024-05-01' = {
  parent: api
  name: 'policy'
  properties: {
    format: 'rawxml'
    value: loadTextContent('../apim/policies/api-policy.xml')
  }
  dependsOn: [
    nvTenant
    nvAudience
    nvAllowed
    nvBackendAudience
    nvHmac
  ]
}

resource apiDiagnostics 'Microsoft.ApiManagement/service/apis/diagnostics@2024-05-01' = {
  parent: api
  name: 'applicationinsights'
  properties: {
    loggerId: logger.id
    alwaysLog: 'allErrors'
    sampling: {
      samplingType: 'fixed'
      percentage: 100
    }
    logClientIp: false
    verbosity: 'error'
    httpCorrelationProtocol: 'W3C'
    // Aucun en-tête ni corps journalisé ; le paramètre de recherche est masqué.
    frontend: {
      request: {
        headers: []
        body: {
          bytes: 0
        }
        dataMasking: {
          queryParams: [
            {
              value: 'search'
              mode: 'Hide'
            }
          ]
        }
      }
      response: {
        headers: []
        body: {
          bytes: 0
        }
      }
    }
    backend: {
      request: {
        headers: []
        body: {
          bytes: 0
        }
      }
      response: {
        headers: []
        body: {
          bytes: 0
        }
      }
    }
  }
}

var operations = [
  {
    name: 'session'
    method: 'GET'
    urlTemplate: '/api/me'
    displayName: 'Session and capabilities'
    templateParameters: []
    policyFile: ''
  }
  {
    name: 'categories'
    method: 'GET'
    urlTemplate: '/api/categories'
    displayName: 'Active service catalogue'
    templateParameters: []
    policyFile: ''
  }
  {
    name: 'tickets'
    method: 'GET'
    urlTemplate: '/api/tickets'
    displayName: 'Authorized request list'
    templateParameters: []
    policyFile: ''
  }
  {
    name: 'createRequest'
    method: 'POST'
    urlTemplate: '/api/tickets'
    displayName: 'Create request'
    templateParameters: []
    policyFile: 'create-ticket'
  }
  {
    name: 'ticket'
    method: 'GET'
    urlTemplate: '/api/tickets/{id}'
    displayName: 'Request detail'
    templateParameters: [
      {
        name: 'id'
        type: 'string'
        required: true
      }
    ]
    policyFile: ''
  }
  {
    name: 'comment'
    method: 'POST'
    urlTemplate: '/api/tickets/{id}/comments'
    displayName: 'Add public comment'
    templateParameters: [
      {
        name: 'id'
        type: 'string'
        required: true
      }
    ]
    policyFile: 'add-comment'
  }
]

resource ops 'Microsoft.ApiManagement/service/apis/operations@2024-05-01' = [
  for op in operations: {
    parent: api
    name: op.name
    properties: {
      displayName: op.displayName
      method: op.method
      urlTemplate: op.urlTemplate
      templateParameters: op.templateParameters
    }
  }
]

resource createTicketPolicy 'Microsoft.ApiManagement/service/apis/operations/policies@2024-05-01' = {
  name: '${apim.name}/${api.name}/createRequest/policy'
  properties: {
    format: 'rawxml'
    value: loadTextContent('../apim/policies/create-ticket.xml')
  }
  dependsOn: [
    ops
  ]
}

resource addCommentPolicy 'Microsoft.ApiManagement/service/apis/operations/policies@2024-05-01' = {
  name: '${apim.name}/${api.name}/comment/policy'
  properties: {
    format: 'rawxml'
    value: loadTextContent('../apim/policies/add-comment.xml')
  }
  dependsOn: [
    ops
  ]
}

// ---------- Entrée Bot Service (optionnelle) ----------
resource nvBotAppId 'Microsoft.ApiManagement/service/namedValues@2024-05-01' = if (withBotIngress) {
  parent: apim
  name: 'bot-app-id'
  properties: {
    displayName: 'bot-app-id'
    value: botAppId
  }
}

resource botApi 'Microsoft.ApiManagement/service/apis@2024-05-01' = if (withBotIngress) {
  parent: apim
  name: 'bot-ingress'
  properties: {
    displayName: 'Bot Service ingress'
    description: 'Relais des activités Teams / Microsoft 365 Copilot vers l\'agent hébergé privé, jeton Bot Framework validé.'
    path: 'bot'
    protocols: [
      'https'
    ]
    serviceUrl: botIngressBackendUrl
    subscriptionRequired: false // authentification par jeton Bot Framework (validate-jwt)
    apiType: 'http'
  }
}

resource botOperation 'Microsoft.ApiManagement/service/apis/operations@2024-05-01' = if (withBotIngress) {
  parent: botApi
  name: 'messages'
  properties: {
    displayName: 'Activity'
    method: 'POST'
    urlTemplate: '/messages'
    templateParameters: []
  }
}

resource botPolicy 'Microsoft.ApiManagement/service/apis/policies@2024-05-01' = if (withBotIngress) {
  parent: botApi
  name: 'policy'
  properties: {
    format: 'rawxml'
    value: loadTextContent('../apim/policies/bot-ingress-policy.xml')
  }
  dependsOn: [
    nvBotAppId
  ]
}

// Seule version exposant categoryGroup (audit/allLogs) ; la version GA 2016-09-01 ne la gère pas.
#disable-next-line use-recent-api-versions
resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: apim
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

output apimName string = apim.name
output apimPrincipalId string = apim.identity.principalId
output gatewayUrl string = apim.properties.gatewayUrl
output apiBaseUrl string = '${apim.properties.gatewayUrl}/${api.properties.path}'
output privateIpAddress string = apim.properties.?privateIPAddresses[?0] ?? ''
output botMessagingEndpoint string = withBotIngress ? '${apim.properties.gatewayUrl}/bot/messages' : ''
