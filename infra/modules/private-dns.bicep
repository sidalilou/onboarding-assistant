// Zones DNS privées des endpoints privés (privatelink.*), mode « create » : zones créées dans le groupe
// du POC et liées aux VNets indiqués. En mode « existing » (zones centrales du hub) ou « policy »
// (enregistrements posés par une Azure Policy du client), ce module n'est pas déployé.
param tags object
param zoneNames array
@description('VNets à lier aux zones (spoke, et VNet du résolveur DNS du hub si besoin).')
param vnetIds array = []

resource zones 'Microsoft.Network/privateDnsZones@2024-06-01' = [
  for zone in zoneNames: {
    name: zone
    location: 'global'
    tags: tags
  }
]

module links 'private-dns-links.bicep' = [
  for (zone, i) in zoneNames: {
    name: 'dns-links-${i}'
    params: {
      tags: tags
      zoneName: zones[i].name
      vnetIds: vnetIds
    }
  }
]
