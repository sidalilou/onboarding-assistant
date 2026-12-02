// Key Vault RBAC : clé HMAC de la passerelle APIM, clé du pont Copilot (COPILOT_BRIDGE_KEY), secret client
// Work IQ du mode direct (WORKIQ_CLIENT_SECRET),
// certificats éventuels. Aucun secret n'est exposé en sortie : seules les URI le sont.
param location string
param tags object
@maxLength(24)
param keyVaultName string
param privateOnly bool = false
@description('Rétention de suppression réversible. Non modifiable après création.')
@minValue(7)
@maxValue(90)
param softDeleteRetentionInDays int = 7
param logAnalyticsWorkspaceId string
@description('Date d\'expiration des secrets (epoch). Renouvelée à chaque provisionnement : rotation au plus tard à un an.')
param secretExpiry int = dateTimeToEpoch(dateTimeAdd(utcNow(), 'P1Y'))
param storeCopilotBridgeKey bool = false
@secure()
@description('Clé HMAC du pont Copilot (64 caractères hexadécimaux), obligatoire si storeCopilotBridgeKey=true.')
param copilotBridgeKey string = ''
param storeWorkiqClientSecret bool = false
@secure()
@description('Secret client de l\'application Entra Work IQ (mode direct), obligatoire si storeWorkiqClientSecret=true.')
param workiqClientSecret string = ''

resource kv 'Microsoft.KeyVault/vaults@2026-02-01' = {
  name: keyVaultName
  location: location
  tags: tags
  properties: {
    tenantId: tenant().tenantId
    sku: {
      family: 'A'
      name: 'standard'
    }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: softDeleteRetentionInDays
    enablePurgeProtection: true
    publicNetworkAccess: privateOnly ? 'Disabled' : 'Enabled'
    networkAcls: {
      defaultAction: privateOnly ? 'Deny' : 'Allow'
      bypass: 'AzureServices'
      ipRules: []
      virtualNetworkRules: []
    }
  }
}

// Valeur vide = secret existant conservé (l'agent lit la clé dans Key Vault, la variable azd peut être vidée).
resource bridgeKey 'Microsoft.KeyVault/vaults/secrets@2026-02-01' = if (storeCopilotBridgeKey && !empty(copilotBridgeKey)) {
  parent: kv
  name: 'copilot-bridge-key'
  properties: {
    value: copilotBridgeKey
    contentType: 'hex'
    attributes: {
      enabled: true
      exp: secretExpiry
    }
  }
}

// Mode Work IQ direct : lu par l'agent (rafraîchissement) et le serveur MCP (échange du code d'autorisation).
resource workiqSecret 'Microsoft.KeyVault/vaults/secrets@2026-02-01' = if (storeWorkiqClientSecret && !empty(workiqClientSecret)) {
  parent: kv
  name: 'workiq-client-secret'
  properties: {
    value: workiqClientSecret
    contentType: 'text'
    attributes: {
      enabled: true
      exp: secretExpiry
    }
  }
}

// Seule version exposant categoryGroup (audit/allLogs) ; la version GA 2016-09-01 ne la gère pas.
#disable-next-line use-recent-api-versions
resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: kv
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

output keyVaultName string = kv.name
output keyVaultId string = kv.id
output keyVaultUri string = kv.properties.vaultUri
