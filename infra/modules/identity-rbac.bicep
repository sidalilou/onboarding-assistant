// RBAC au plus juste.
// - Identité managée du projet : AcrPull sur l'ACR (tirage des images hosted agent).
// - Déployeur (optionnel) : Azure AI User sur le compte, AcrPush sur l'ACR ; sur AI Search, droits
//   d'administration de l'index (tools/index_knowledge.py). Le rôle « Foundry Project Manager »
//   requis pour déployer un hosted agent reste attribué hors Bicep.
// - Identité d'agent Entra (créée au déploiement du hosted agent) : lecture de l'index et du seul
//   secret du pont Copilot. Renseigner agentPrincipalId puis relancer `azd provision`.
param accountName string
param registryName string
param projectPrincipalId string
@description('ID de ressource du projet (nom stable des attributions de rôle).')
param projectResourceId string
param principalId string = ''
param principalType string = 'User'
@description('Object ID de l\'identité d\'agent Entra. Vide = aucun rôle runtime.')
param agentPrincipalId string = ''
param searchName string = ''
param keyVaultName string = ''
param bridgeKeySecretName string = ''
@description('Secret client Work IQ (mode direct). Vide = aucun rôle.')
param workiqSecretName string = ''

var roles = {
  azureAiUser: '53ca6127-db72-4b80-b1b0-d745d6d5456d'
  acrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
  acrPush: '8311e382-0749-4cb8-b61a-304f252e45ec'
  searchIndexDataReader: '1407120a-92aa-4202-b7e9-c0e197c71c8f'
  searchIndexDataContributor: '8ebe5a00-799e-43f5-93ac-243d3dce84a7'
  searchServiceContributor: '7ca78c08-252a-4471-8644-bb5ff32d4ba0'
  keyVaultSecretsUser: '4633458b-17de-408a-b874-0445c86b69e6'
}

var withSearch = !empty(searchName)
var withBridgeSecret = !empty(keyVaultName) && !empty(bridgeKeySecretName)
var withWorkiqSecret = !empty(keyVaultName) && !empty(workiqSecretName)

resource workiqVault 'Microsoft.KeyVault/vaults@2026-02-01' existing = if (withWorkiqSecret) {
  name: keyVaultName

  resource workiqSecret 'secrets' existing = {
    name: workiqSecretName
  }
}

resource account 'Microsoft.CognitiveServices/accounts@2026-09-01' existing = {
  name: accountName
}

resource registry 'Microsoft.ContainerRegistry/registries@2025-11-01' existing = {
  name: registryName
}

resource search 'Microsoft.Search/searchServices@2025-05-01' existing = if (withSearch) {
  name: searchName
}

resource kv 'Microsoft.KeyVault/vaults@2026-02-01' existing = if (withBridgeSecret) {
  name: keyVaultName

  resource bridgeSecret 'secrets' existing = {
    name: bridgeKeySecretName
  }
}

resource projectAcrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: registry
  name: guid(registry.id, projectResourceId, roles.acrPull)
  properties: {
    principalId: projectPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPull)
  }
}

resource devAiUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(principalId)) {
  scope: account
  name: guid(account.id, principalId, roles.azureAiUser)
  properties: {
    principalId: principalId
    principalType: principalType
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.azureAiUser)
  }
}

// Appels du modèle par l'identité d'agent. `azd deploy` l'accorde lui-même ; le déploiement par l'API
// (registre privé, tools/deploy-agent-entreprise.ps1) ne le fait pas.
resource agentAiUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(agentPrincipalId)) {
  scope: account
  name: guid(account.id, agentPrincipalId, roles.azureAiUser)
  properties: {
    principalId: agentPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.azureAiUser)
  }
}

resource devAcrPush 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(principalId)) {
  scope: registry
  name: guid(registry.id, principalId, roles.acrPush)
  properties: {
    principalId: principalId
    principalType: principalType
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPush)
  }
}

resource devSearchRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for role in [roles.searchServiceContributor, roles.searchIndexDataContributor]: if (withSearch && !empty(principalId)) {
    scope: search
    name: guid(search.id, principalId, role)
    properties: {
      principalId: principalId
      principalType: principalType
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', role)
    }
  }
]

resource agentSearchReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (withSearch && !empty(agentPrincipalId)) {
  scope: search
  name: guid(search.id, agentPrincipalId, roles.searchIndexDataReader)
  properties: {
    principalId: agentPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.searchIndexDataReader)
  }
}

// Portée limitée au secret, pas au coffre entier.
resource agentBridgeSecretUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (withBridgeSecret && !empty(agentPrincipalId)) {
  scope: kv::bridgeSecret
  name: guid(kv::bridgeSecret.id, agentPrincipalId, roles.keyVaultSecretsUser)
  properties: {
    principalId: agentPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.keyVaultSecretsUser)
  }
}

// Mode Work IQ direct : rafraîchissement du jeton délégué (secret client), portée limitée à ce secret.
resource agentWorkiqSecretUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (withWorkiqSecret && !empty(agentPrincipalId)) {
  scope: workiqVault::workiqSecret
  name: guid(workiqVault::workiqSecret.id, agentPrincipalId, roles.keyVaultSecretsUser)
  properties: {
    principalId: agentPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.keyVaultSecretsUser)
  }
}
