// TEST — hub simulé : VNet, Azure Firewall Basic (filtrage FQDN HTTP/S, pas de proxy DNS), journaux dédiés.
param location string
param tags object
param prefix string
param hubAddressPrefix string
param firewallSubnetPrefix string
param firewallManagementSubnetPrefix string
param siteAddressPrefix string
param spokeAddressPrefix string
param allowedFqdns array
param spokeVnetId string = ''

resource law 'Microsoft.OperationalInsights/workspaces@2025-07-01' = {
  name: 'log-${prefix}'
  location: location
  tags: tags
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: 30
    workspaceCapping: {
      dailyQuotaGb: 1
    }
    features: {
      enableLogAccessUsingOnlyResourcePermissions: true
    }
  }
}

resource vnet 'Microsoft.Network/virtualNetworks@2025-07-01' = {
  name: 'vnet-${prefix}'
  location: location
  tags: tags
  properties: {
    addressSpace: {
      addressPrefixes: [
        hubAddressPrefix
      ]
    }
    subnets: [
      {
        name: 'AzureFirewallSubnet'
        properties: {
          addressPrefix: firewallSubnetPrefix
        }
      }
      {
        // Obligatoire pour le niveau Basic (trafic de gestion du pare-feu).
        name: 'AzureFirewallManagementSubnet'
        properties: {
          addressPrefix: firewallManagementSubnetPrefix
        }
      }
    ]
  }
}

resource hubToSpoke 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2025-07-01' = if (!empty(spokeVnetId)) {
  parent: vnet
  name: 'peer-to-spoke'
  properties: {
    remoteVirtualNetwork: {
      id: spokeVnetId
    }
    allowVirtualNetworkAccess: true
    allowForwardedTraffic: true
    allowGatewayTransit: false
    useRemoteGateways: false
  }
}

resource pipData 'Microsoft.Network/publicIPAddresses@2025-07-01' = {
  name: 'pip-${prefix}-fw'
  location: location
  tags: tags
  sku: {
    name: 'Standard'
  }
  properties: {
    publicIPAllocationMethod: 'Static'
  }
}

resource pipMgmt 'Microsoft.Network/publicIPAddresses@2025-07-01' = {
  name: 'pip-${prefix}-fw-mgmt'
  location: location
  tags: tags
  sku: {
    name: 'Standard'
  }
  properties: {
    publicIPAllocationMethod: 'Static'
  }
}

resource policy 'Microsoft.Network/firewallPolicies@2025-07-01' = {
  name: 'afwp-${prefix}'
  location: location
  tags: tags
  properties: {
    sku: {
      tier: 'Basic'
    }
    threatIntelMode: 'Alert'
    // SNAT systématique (comme un hub raccordé à un site) : le site répond à l'IP du pare-feu, sans dépendre
    // de ses propres routes de retour (le répartiteur interne de Container Apps ne les suit pas).
    snat: {
      privateRanges: [
        '255.255.255.255/32'
      ]
    }
  }
}

resource rules 'Microsoft.Network/firewallPolicies/ruleCollectionGroups@2025-07-01' = {
  parent: policy
  name: 'poc-onb-spoke'
  properties: {
    priority: 200
    ruleCollections: [
      {
        ruleCollectionType: 'FirewallPolicyFilterRuleCollection'
        name: 'spoke-to-site'
        priority: 200
        action: {
          type: 'Allow'
        }
        rules: [
          {
            ruleType: 'NetworkRule'
            name: 'itsm-https'
            ipProtocols: [
              'TCP'
            ]
            sourceAddresses: [
              spokeAddressPrefix
            ]
            destinationAddresses: [
              siteAddressPrefix
            ]
            destinationPorts: [
              '443'
            ]
          }
        ]
      }
      {
        ruleCollectionType: 'FirewallPolicyFilterRuleCollection'
        name: 'spoke-internet-allow-list'
        priority: 300
        action: {
          type: 'Allow'
        }
        rules: [
          {
            ruleType: 'ApplicationRule'
            name: 'allowed-fqdns'
            sourceAddresses: [
              spokeAddressPrefix
              siteAddressPrefix
            ]
            protocols: [
              {
                protocolType: 'Https'
                port: 443
              }
            ]
            targetFqdns: allowedFqdns
          }
          {
            // Faux site : tirage de son image dans le registre du hub de test.
            ruleType: 'ApplicationRule'
            name: 'site-registry'
            sourceAddresses: [
              siteAddressPrefix
            ]
            protocols: [
              {
                protocolType: 'Https'
                port: 443
              }
            ]
            targetFqdns: [
              '*.azurecr.io'
              '*.blob.${environment().suffixes.storage}'
            ]
          }
        ]
      }
    ]
  }
}

resource firewall 'Microsoft.Network/azureFirewalls@2025-07-01' = {
  name: 'afw-${prefix}'
  location: location
  tags: tags
  properties: {
    sku: {
      name: 'AZFW_VNet'
      tier: 'Basic'
    }
    firewallPolicy: {
      id: policy.id
    }
    ipConfigurations: [
      {
        name: 'data'
        properties: {
          subnet: {
            id: '${vnet.id}/subnets/AzureFirewallSubnet'
          }
          publicIPAddress: {
            id: pipData.id
          }
        }
      }
    ]
    managementIpConfiguration: {
      name: 'management'
      properties: {
        subnet: {
          id: '${vnet.id}/subnets/AzureFirewallManagementSubnet'
        }
        publicIPAddress: {
          id: pipMgmt.id
        }
      }
    }
  }
  dependsOn: [
    rules
  ]
}

// Tables dédiées (AZFWApplicationRule, AZFWNetworkRule…) : preuves des flux autorisés et refusés.
#disable-next-line use-recent-api-versions
resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: firewall
  properties: {
    workspaceId: law.id
    logAnalyticsDestinationType: 'Dedicated'
    logs: [
      {
        categoryGroup: 'allLogs'
        enabled: true
      }
    ]
  }
}

output vnetId string = vnet.id
output firewallName string = firewall.name
output firewallPrivateIp string = firewall.properties.ipConfigurations[0].properties.privateIPAddress
output logAnalyticsId string = law.id
output logAnalyticsCustomerId string = law.properties.customerId
