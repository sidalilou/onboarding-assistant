// Spoke réseau du POC (enableNetworkIsolation=true).
// Deux modes :
// - existingVnetResourceId vide : le spoke est créé ici (sous-réseaux, NSG, table de routage,
//   appairage vers le hub du client) ;
// - existingVnetResourceId renseigné : le spoke est fourni par la landing zone du client. Les
//   sous-réseaux doivent déjà exister (mêmes noms), avec leurs NSG et routes ; rien n'est modifié.
param location string
param tags object
param vnetName string
@description('ID d\'un VNet spoke existant (landing zone). Vide = création du VNet.')
param existingVnetResourceId string = ''
param vnetAddressPrefixes array

@description('Sous-réseau délégué à Microsoft.App/environments, réservé à un seul compte Foundry (/27 minimum, /24 conseillé).')
param agentSubnetName string = 'snet-agent'
param agentSubnetPrefix string
param privateEndpointSubnetName string = 'snet-pe'
param privateEndpointSubnetPrefix string
@description('Sous-réseau APIM en injection VNet interne (niveaux Developer ou Premium), sans délégation.')
param apimSubnetName string = 'snet-apim'
param apimSubnetPrefix string
param deployApimSubnet bool = false
@description('Sous-réseau de l\'environnement Container Apps du serveur MCP (délégué, /27 minimum).')
param acaSubnetName string = 'snet-aca'
param acaSubnetPrefix string
param deployAcaSubnet bool = false
@description('Préfixe source autorisé en entrée HTTPS sur le sous-réseau Container Apps (Internet si ingress public).')
param acaIngressSourcePrefix string = 'VirtualNetwork'

@description('Serveurs DNS du VNet (résolveur DNS privé ou proxy DNS du pare-feu du hub). Vide = DNS Azure.')
param dnsServers array = []
@description('ID du VNet hub du client. Renseigné = appairage spoke vers hub (l\'appairage inverse est posé par l\'équipe réseau).')
param hubVnetResourceId string = ''
@description('Utiliser la passerelle VPN/ExpressRoute du hub (le hub doit autoriser le transit de passerelle).')
param useHubGateway bool = false
@description('IP privée du pare-feu du hub. Renseignée = route par défaut 0.0.0.0/0 vers le pare-feu.')
param hubFirewallPrivateIp string = ''

var createVnet = empty(existingVnetResourceId)
var vnetId = createVnet ? vnet.id : existingVnetResourceId
var forceTunnel = createVnet && !empty(hubFirewallPrivateIp)
// Sans pare-feu du hub, l'accès sortant implicite reste nécessaire (Entra ID, Bot Service, Azure Monitor).
// En production, la sortie passe par le pare-feu du hub ou une passerelle NAT.
var implicitOutbound = !forceTunnel
var spokeRouteTableId = resourceId('Microsoft.Network/routeTables', 'rt-${vnetName}')
var apimRouteTableId = resourceId('Microsoft.Network/routeTables', 'rt-${vnetName}-apim')

// Règle commune : pas de rebond RDP/SSH depuis les sous-réseaux applicatifs.
var denyLateralRules = [
  {
    name: 'deny-outbound-rdp-ssh'
    properties: {
      priority: 4000
      direction: 'Outbound'
      access: 'Deny'
      protocol: 'Tcp'
      sourceAddressPrefix: '*'
      sourcePortRange: '*'
      destinationAddressPrefix: 'VirtualNetwork'
      destinationPortRanges: [
        '22'
        '3389'
      ]
    }
  }
]

var denyInternetInbound = {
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

resource nsgAgent 'Microsoft.Network/networkSecurityGroups@2025-07-01' = if (createVnet) {
  name: 'nsg-${vnetName}-${agentSubnetName}'
  location: location
  tags: tags
  properties: {
    securityRules: concat([denyInternetInbound], denyLateralRules)
  }
}

resource nsgPe 'Microsoft.Network/networkSecurityGroups@2025-07-01' = if (createVnet) {
  name: 'nsg-${vnetName}-${privateEndpointSubnetName}'
  location: location
  tags: tags
  properties: {
    securityRules: [
      {
        name: 'allow-https-from-vnet'
        properties: {
          priority: 100
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourceAddressPrefix: 'VirtualNetwork'
          sourcePortRange: '*'
          destinationAddressPrefix: 'VirtualNetwork'
          destinationPortRange: '443'
        }
      }
      {
        name: 'deny-all-inbound'
        properties: {
          priority: 4096
          direction: 'Inbound'
          access: 'Deny'
          protocol: '*'
          sourceAddressPrefix: '*'
          sourcePortRange: '*'
          destinationAddressPrefix: '*'
          destinationPortRange: '*'
        }
      }
      denyLateralRules[0]
    ]
  }
}

// Règles requises par APIM en injection VNet interne (plateforme stv2).
resource nsgApim 'Microsoft.Network/networkSecurityGroups@2025-07-01' = if (createVnet && deployApimSubnet) {
  name: 'nsg-${vnetName}-${apimSubnetName}'
  location: location
  tags: tags
  properties: {
    securityRules: concat(
      [
        {
          name: 'allow-apim-management'
          properties: {
            priority: 100
            direction: 'Inbound'
            access: 'Allow'
            protocol: 'Tcp'
            sourceAddressPrefix: 'ApiManagement'
            sourcePortRange: '*'
            destinationAddressPrefix: 'VirtualNetwork'
            destinationPortRange: '3443'
          }
        }
        {
          name: 'allow-azure-load-balancer'
          properties: {
            priority: 110
            direction: 'Inbound'
            access: 'Allow'
            protocol: 'Tcp'
            sourceAddressPrefix: 'AzureLoadBalancer'
            sourcePortRange: '*'
            destinationAddressPrefix: 'VirtualNetwork'
            destinationPortRange: '6390'
          }
        }
        {
          name: 'allow-https-from-vnet'
          properties: {
            priority: 120
            direction: 'Inbound'
            access: 'Allow'
            protocol: 'Tcp'
            sourceAddressPrefix: 'VirtualNetwork'
            sourcePortRange: '*'
            destinationAddressPrefix: 'VirtualNetwork'
            destinationPortRange: '443'
          }
        }
        denyInternetInbound
        {
          name: 'allow-storage'
          properties: {
            priority: 100
            direction: 'Outbound'
            access: 'Allow'
            protocol: 'Tcp'
            sourceAddressPrefix: 'VirtualNetwork'
            sourcePortRange: '*'
            destinationAddressPrefix: 'Storage'
            destinationPortRange: '443'
          }
        }
        {
          name: 'allow-sql'
          properties: {
            priority: 110
            direction: 'Outbound'
            access: 'Allow'
            protocol: 'Tcp'
            sourceAddressPrefix: 'VirtualNetwork'
            sourcePortRange: '*'
            destinationAddressPrefix: 'Sql'
            destinationPortRange: '1433'
          }
        }
        {
          name: 'allow-key-vault'
          properties: {
            priority: 120
            direction: 'Outbound'
            access: 'Allow'
            protocol: 'Tcp'
            sourceAddressPrefix: 'VirtualNetwork'
            sourcePortRange: '*'
            destinationAddressPrefix: 'AzureKeyVault'
            destinationPortRange: '443'
          }
        }
        {
          name: 'allow-azure-monitor'
          properties: {
            priority: 130
            direction: 'Outbound'
            access: 'Allow'
            protocol: 'Tcp'
            sourceAddressPrefix: 'VirtualNetwork'
            sourcePortRange: '*'
            destinationAddressPrefix: 'AzureMonitor'
            destinationPortRanges: [
              '443'
              '1886'
            ]
          }
        }
      ],
      denyLateralRules
    )
  }
}

resource nsgAca 'Microsoft.Network/networkSecurityGroups@2025-07-01' = if (createVnet && deployAcaSubnet) {
  name: 'nsg-${vnetName}-${acaSubnetName}'
  location: location
  tags: tags
  properties: {
    securityRules: concat(
      [
        {
          name: 'allow-https-ingress'
          properties: {
            priority: 100
            direction: 'Inbound'
            access: 'Allow'
            protocol: 'Tcp'
            sourceAddressPrefix: acaIngressSourcePrefix
            sourcePortRange: '*'
            destinationAddressPrefix: 'VirtualNetwork'
            destinationPortRange: '443'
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
        denyInternetInbound
      ],
      denyLateralRules
    )
  }
}

// Route par défaut vers le pare-feu du hub (filtrage des flux sortants par le client).
// Les routes système de l'appairage restent plus spécifiques : les endpoints privés ne sont pas détournés.
resource spokeRouteTable 'Microsoft.Network/routeTables@2025-07-01' = if (forceTunnel) {
  name: 'rt-${vnetName}'
  location: location
  tags: tags
  properties: {
    disableBgpRoutePropagation: true
    routes: [
      {
        name: 'default-to-hub-firewall'
        properties: {
          addressPrefix: '0.0.0.0/0'
          nextHopType: 'VirtualAppliance'
          nextHopIpAddress: hubFirewallPrivateIp
        }
      }
    ]
  }
}

// APIM stv2 : le trafic du plan de contrôle (balise ApiManagement) ne doit pas traverser le pare-feu.
resource apimRouteTable 'Microsoft.Network/routeTables@2025-07-01' = if (forceTunnel && deployApimSubnet) {
  name: 'rt-${vnetName}-apim'
  location: location
  tags: tags
  properties: {
    disableBgpRoutePropagation: true
    routes: [
      {
        name: 'apim-control-plane'
        properties: {
          addressPrefix: 'ApiManagement'
          nextHopType: 'Internet'
        }
      }
      {
        name: 'default-to-hub-firewall'
        properties: {
          addressPrefix: '0.0.0.0/0'
          nextHopType: 'VirtualAppliance'
          nextHopIpAddress: hubFirewallPrivateIp
        }
      }
    ]
  }
}

var agentSubnet = {
  name: agentSubnetName
  properties: {
    addressPrefix: agentSubnetPrefix
    defaultOutboundAccess: implicitOutbound
    networkSecurityGroup: {
      id: nsgAgent.id
    }
    routeTable: forceTunnel ? { id: spokeRouteTableId } : null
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

var peSubnet = {
  name: privateEndpointSubnetName
  properties: {
    addressPrefix: privateEndpointSubnetPrefix
    defaultOutboundAccess: false
    // NSG appliqué au trafic des endpoints privés.
    privateEndpointNetworkPolicies: 'NetworkSecurityGroupEnabled'
    networkSecurityGroup: {
      id: nsgPe.id
    }
  }
}

var apimSubnet = {
  name: apimSubnetName
  properties: {
    addressPrefix: apimSubnetPrefix
    defaultOutboundAccess: implicitOutbound
    networkSecurityGroup: {
      id: nsgApim.id
    }
    routeTable: forceTunnel ? { id: apimRouteTableId } : null
  }
}

var acaSubnet = {
  name: acaSubnetName
  properties: {
    addressPrefix: acaSubnetPrefix
    defaultOutboundAccess: implicitOutbound
    networkSecurityGroup: {
      id: nsgAca.id
    }
    routeTable: forceTunnel ? { id: spokeRouteTableId } : null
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

resource vnet 'Microsoft.Network/virtualNetworks@2025-07-01' = if (createVnet) {
  name: vnetName
  location: location
  tags: tags
  properties: {
    addressSpace: {
      addressPrefixes: vnetAddressPrefixes
    }
    dhcpOptions: empty(dnsServers) ? null : {
      dnsServers: dnsServers
    }
    subnets: concat(
      [
        agentSubnet
        peSubnet
      ],
      deployApimSubnet ? [apimSubnet] : [],
      deployAcaSubnet ? [acaSubnet] : []
    )
  }
  dependsOn: [
    spokeRouteTable
    apimRouteTable
  ]
}

resource hubPeering 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2025-07-01' = if (createVnet && !empty(hubVnetResourceId)) {
  parent: vnet
  name: 'peer-to-hub'
  properties: {
    remoteVirtualNetwork: {
      id: hubVnetResourceId
    }
    allowVirtualNetworkAccess: true
    allowForwardedTraffic: true
    allowGatewayTransit: false
    useRemoteGateways: useHubGateway
  }
}

output vnetId string = vnetId
output agentSubnetId string = '${vnetId}/subnets/${agentSubnetName}'
output privateEndpointSubnetId string = '${vnetId}/subnets/${privateEndpointSubnetName}'
output apimSubnetId string = deployApimSubnet ? '${vnetId}/subnets/${apimSubnetName}' : ''
output acaSubnetId string = deployAcaSubnet ? '${vnetId}/subnets/${acaSubnetName}' : ''
