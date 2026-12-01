// Endpoint privé générique + groupe de zones DNS (omis si aucune zone : mode policy).
param location string
param tags object
param name string
param subnetId string
param targetResourceId string
param groupId string
@description('IDs des zones DNS privées à associer.')
param dnsZoneIds array = []

var zones = filter(dnsZoneIds, z => !empty(z))

resource pe 'Microsoft.Network/privateEndpoints@2025-07-01' = {
  name: name
  location: location
  tags: tags
  properties: {
    subnet: {
      id: subnetId
    }
    customNetworkInterfaceName: 'nic-${name}'
    privateLinkServiceConnections: [
      {
        name: groupId
        properties: {
          privateLinkServiceId: targetResourceId
          groupIds: [
            groupId
          ]
        }
      }
    ]
  }
}

resource dnsGroup 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2025-07-01' = if (!empty(zones)) {
  parent: pe
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [
      for zoneId in zones: {
        name: replace(last(split(zoneId, '/')), '.', '-')
        properties: {
          privateDnsZoneId: zoneId
        }
      }
    ]
  }
}

output privateEndpointId string = pe.id
