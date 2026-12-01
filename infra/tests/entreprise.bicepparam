// Jeu de paramètres de validation du mode entreprise (spoke raccordé à un hub fictif).
// Identifiants fictifs (GUID nul, noms génériques) : à remplacer par ceux de la landing zone.
using '../main.bicep'

param environmentName = 'ent'
param location = 'swedencentral'
param enableNetworkIsolation = true
param hubVnetResourceId = '/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-hub/providers/Microsoft.Network/virtualNetworks/vnet-hub'
param hubFirewallPrivateIp = '10.0.0.4'
param dnsServers = [
  '10.0.0.4'
  '10.0.0.5'
]
param privateDnsZonesMode = 'existing'
param existingPrivateDnsZonesResourceGroupId = '/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-dns'
param deploySearch = true
param deployApim = true
param apimSku = 'Developer'
param apimBackendUrl = 'https://itsm.example.invalid'
param apimGatewayHmacKey = readEnvironmentVariable('APIM_GATEWAY_HMAC_KEY', '')
param apimBotIngressBackendUrl = 'https://agent.example.invalid/activity'
param apimBotAppId = '00000000-0000-0000-0000-000000000000'
param storeCopilotBridgeKeyInVault = true
param copilotBridgeKey = readEnvironmentVariable('COPILOT_BRIDGE_KEY', '')
param deployMcpServer = true
param mcpInternalOnly = true
param keyVaultSoftDeleteRetentionInDays = 90
// Work IQ direct : page de connexion sur le serveur MCP, secret client dans Key Vault.
param workiqClientId = '00000000-0000-0000-0000-000000000000'
param storeWorkiqClientSecretInVault = true
param workiqClientSecret = readEnvironmentVariable('WORKIQ_CLIENT_SECRET', '')
