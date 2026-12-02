// TEST — zones DNS privées « centrales » du hub simulé : privatelink.* (enregistrements posés par les
// endpoints privés du spoke, mode existing) et zone du faux site (domaine par défaut de l'environnement interne).
// Les liens vers le spoke sont posés ici par « l'équipe réseau » (deuxième passe), comme dans une landing zone.
param tags object
param zoneNames array
param siteZoneName string
param siteStaticIp string
param vnetIds array

resource zones 'Microsoft.Network/privateDnsZones@2024-06-01' = [
  for zone in zoneNames: {
    name: zone
    location: 'global'
    tags: tags
  }
]

resource zoneLinks 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2024-06-01' = [
  for pair in flatten(map(range(0, length(zoneNames)), i => map(vnetIds, v => { zone: i, vnet: v }))): {
    parent: zones[pair.zone]
    name: 'link-${uniqueString(pair.vnet)}'
    location: 'global'
    tags: tags
    properties: {
      registrationEnabled: false
      virtualNetwork: {
        id: pair.vnet
      }
    }
  }
]

resource siteZone 'Microsoft.Network/privateDnsZones@2024-06-01' = {
  name: siteZoneName
  location: 'global'
  tags: tags
}

resource siteRecords 'Microsoft.Network/privateDnsZones/A@2024-06-01' = [
  for record in ['*', '@']: {
    parent: siteZone
    name: record
    properties: {
      ttl: 300
      aRecords: [
        {
          ipv4Address: siteStaticIp
        }
      ]
    }
  }
]

resource siteLinks 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2024-06-01' = [
  for vnetId in vnetIds: {
    parent: siteZone
    name: 'link-${uniqueString(vnetId)}'
    location: 'global'
    tags: tags
    properties: {
      registrationEnabled: false
      virtualNetwork: {
        id: vnetId
      }
    }
  }
]
