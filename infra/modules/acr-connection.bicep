// Connexion « ContainerRegistry » du projet Foundry vers l'ACR (prérequis du déploiement
// des hosted agents en conteneur ; même forme que Azure-Samples/azd-ai-starter-basic).
param accountName string
param projectName string
param connectionName string
param registryId string
param loginServer string
param projectPrincipalId string

resource account 'Microsoft.CognitiveServices/accounts@2026-09-01' existing = {
  name: accountName

  resource project 'projects' existing = {
    name: projectName
  }
}

resource acrConnection 'Microsoft.CognitiveServices/accounts/projects/connections@2026-09-01' = {
  parent: account::project
  name: connectionName
  properties: {
    category: 'ContainerRegistry'
    target: loginServer
    authType: 'ManagedIdentity'
    isSharedToAll: true
    credentials: {
      clientId: projectPrincipalId
      resourceId: registryId
    }
    metadata: {
      ResourceId: registryId
    }
  }
}

output connectionName string = acrConnection.name