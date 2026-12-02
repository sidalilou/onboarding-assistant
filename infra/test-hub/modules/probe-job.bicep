// TEST — tâche Container Apps (déclenchement manuel) dans l'environnement du serveur MCP : même sous-réseau,
// même route vers le pare-feu du hub, même DNS. Sorties dans ContainerAppConsoleLogs (Log Analytics du spoke).
// Identité dédiée « Azure AI User » sur le compte Foundry : invocation de l'agent par l'endpoint privé.
param location string
param tags object
param environmentId string
param accountName string
param targets array

var azureAiUser = '53ca6127-db72-4b80-b1b0-d745d6d5456d'

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' = {
  name: 'id-job-netprobe'
  location: location
  tags: tags
}

resource account 'Microsoft.CognitiveServices/accounts@2026-09-01' existing = {
  name: accountName
}

resource aiUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: account
  name: guid(account.id, identity.id, azureAiUser)
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', azureAiUser)
  }
}

resource job 'Microsoft.App/jobs@2025-07-01' = {
  name: 'job-netprobe'
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identity.id}': {}
    }
  }
  properties: {
    environmentId: environmentId
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 600
      replicaRetryLimit: 0
      manualTriggerConfig: {
        parallelism: 1
        replicaCompletionCount: 1
      }
    }
    template: {
      containers: [
        {
          name: 'probe'
          // Image Microsoft (MCR) : son téléchargement passe lui aussi par le pare-feu du hub.
          image: 'mcr.microsoft.com/azure-cli:latest'
          command: [
            '/bin/sh'
            '-c'
            'echo "$NETPROBE_SCRIPT" | base64 -d | python3 -'
          ]
          env: [
            {
              name: 'NETPROBE_SCRIPT'
              value: base64(loadTextContent('../probe/probe.py'))
            }
            {
              name: 'NETPROBE_TARGETS'
              value: string(targets)
            }
            {
              name: 'AZURE_CLIENT_ID'
              value: identity.properties.clientId
            }
          ]
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
        }
      ]
    }
  }
  dependsOn: [
    aiUser
  ]
}

output jobName string = job.name
