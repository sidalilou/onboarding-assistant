// TEST — faux « site » du client : joignable uniquement par le hub (appairage hub ↔ site, pas d'appairage avec
// le spoke). API ITSM fictive (bouchon mock-api, données fictives) sur Container Apps interne : HTTPS avec le
// certificat géré du domaine par défaut, résolu par une zone DNS privée (module central-dns).
param location string
param tags object
param prefix string
param suffix string
param siteAddressPrefix string
param siteSubnetPrefix string
param spokeAddressPrefix string
param firewallPrivateIp string
@description('Sous-réseau du pare-feu du hub (adresses SNAT des instances).')
param firewallSubnetPrefix string
param hubVnetName string
param image string = ''
param logAnalyticsWorkspaceId string

var placeholder = empty(image)
var acrPullRole = '7f951dda-4ed3-4680-a7ca-43fe172d538d'

// Route retour : le site joint le spoke par le pare-feu du hub (pas de transit d'appairage).
resource routes 'Microsoft.Network/routeTables@2025-07-01' = {
  name: 'rt-${prefix}-site'
  location: location
  tags: tags
  properties: {
    disableBgpRoutePropagation: true
    routes: [
      {
        // Sortie Internet du site par le pare-feu : sans elle, l'entrée de l'environnement Container Apps
        // reste indisponible (sondes du répartiteur en échec, aucun journal).
        name: 'default-via-hub-firewall'
        properties: {
          addressPrefix: '0.0.0.0/0'
          nextHopType: 'VirtualAppliance'
          nextHopIpAddress: firewallPrivateIp
        }
      }
      {
        name: 'spoke-via-hub-firewall'
        properties: {
          addressPrefix: spokeAddressPrefix
          nextHopType: 'VirtualAppliance'
          nextHopIpAddress: firewallPrivateIp
        }
      }
    ]
  }
}

resource nsg 'Microsoft.Network/networkSecurityGroups@2025-07-01' = {
  name: 'nsg-${prefix}-site'
  location: location
  tags: tags
  properties: {
    securityRules: [
      {
        name: 'allow-tcp-from-spoke'
        properties: {
          priority: 100
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          // Pare-feu du hub (SNAT) et, sans SNAT, le spoke.
          sourceAddressPrefixes: [
            firewallSubnetPrefix
            spokeAddressPrefix
          ]
          sourcePortRange: '*'
          destinationAddressPrefix: siteAddressPrefix
          // Le répartiteur interne de Container Apps renvoie vers des ports de nœud : le filtrage 443 se fait au pare-feu.
          destinationPortRange: '*'
        }
      }
      {
        name: 'allow-azure-load-balancer'
        properties: {
          priority: 110
          direction: 'Inbound'
          access: 'Allow'
          protocol: '*'
          sourceAddressPrefix: 'AzureLoadBalancer'
          sourcePortRange: '*'
          destinationAddressPrefix: 'VirtualNetwork'
          destinationPortRange: '*'
        }
      }
      {
        name: 'deny-internet-inbound'
        properties: {
          priority: 4096
          direction: 'Inbound'
          access: 'Deny'
          protocol: '*'
          sourceAddressPrefix: 'Internet'
          sourcePortRange: '*'
          destinationAddressPrefix: '*'
          destinationPortRange: '*'
        }
      }
    ]
  }
}

resource vnet 'Microsoft.Network/virtualNetworks@2025-07-01' = {
  name: 'vnet-${prefix}-site'
  location: location
  tags: tags
  properties: {
    addressSpace: {
      addressPrefixes: [
        siteAddressPrefix
      ]
    }
    subnets: [
      {
        name: 'snet-site-aca'
        properties: {
          addressPrefix: siteSubnetPrefix
          networkSecurityGroup: {
            id: nsg.id
          }
          routeTable: {
            id: routes.id
          }
          delegations: [
            {
              name: 'Microsoft.App.environments'
              properties: {
                serviceName: 'Microsoft.App/environments'
              }
            }
          ]
        }
      }
    ]
  }
}

resource siteHubPeering 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2025-07-01' = {
  parent: vnet
  name: 'peer-to-hub'
  properties: {
    remoteVirtualNetwork: {
      id: hubVnet.id
    }
    allowVirtualNetworkAccess: true
    allowForwardedTraffic: true
    allowGatewayTransit: false
    useRemoteGateways: false
  }
}

resource hubVnet 'Microsoft.Network/virtualNetworks@2025-07-01' existing = {
  name: hubVnetName
}

resource hubSitePeering 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2025-07-01' = {
  parent: hubVnet
  name: 'peer-to-site'
  properties: {
    remoteVirtualNetwork: {
      id: vnet.id
    }
    allowVirtualNetworkAccess: true
    allowForwardedTraffic: true
    allowGatewayTransit: false
    useRemoteGateways: false
  }
}

resource registry 'Microsoft.ContainerRegistry/registries@2025-11-01' = {
  name: replace('cr${prefix}${suffix}', '-', '')
  location: location
  tags: tags
  sku: {
    name: 'Basic'
  }
  properties: {
    adminUserEnabled: false
    anonymousPullEnabled: false
  }
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' = {
  name: 'id-${prefix}-site'
  location: location
  tags: tags
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: registry
  name: guid(registry.id, identity.id, acrPullRole)
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRole)
  }
}

resource environment 'Microsoft.App/managedEnvironments@2025-07-01' = {
  name: 'cae-${prefix}-site'
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'azure-monitor'
    }
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
    vnetConfiguration: {
      infrastructureSubnetId: '${vnet.id}/subnets/snet-site-aca'
      internal: true
    }
    zoneRedundant: false
  }
}

#disable-next-line use-recent-api-versions
resource environmentDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: environment
  properties: {
    workspaceId: logAnalyticsWorkspaceId
    logs: [
      {
        categoryGroup: 'allLogs'
        enabled: true
      }
    ]
  }
}

resource app 'Microsoft.App/containerApps@2025-07-01' = {
  name: 'ca-itsm'
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identity.id}': {}
    }
  }
  properties: {
    environmentId: environment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        // Environnement interne : « external » = joignable depuis les réseaux raccordés, jamais depuis Internet.
        external: true
        targetPort: placeholder ? 80 : 8080
        transport: 'auto'
        allowInsecure: false
      }
      registries: placeholder
        ? []
        : [
            {
              server: registry.properties.loginServer
              identity: identity.id
            }
          ]
    }
    template: {
      containers: [
        {
          name: 'itsm'
          image: placeholder ? 'mcr.microsoft.com/k8se/quickstart:latest' : image
          resources: {
            cpu: json('0.25')
            memory: '0.5Gi'
          }
        }
      ]
      scale: {
        minReplicas: 1
        maxReplicas: 1
      }
    }
  }
  dependsOn: [
    acrPull
  ]
}

output vnetId string = vnet.id
output registryName string = registry.name
output defaultDomain string = environment.properties.defaultDomain
output staticIp string = environment.properties.staticIp
output url string = 'https://${app.properties.configuration.ingress.fqdn}'
