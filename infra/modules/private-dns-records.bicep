// Zone DNS privée propre à une ressource injectée dans le VNet (APIM interne, Container Apps interne) :
// enregistrements A vers l'IP privée, zone limitée au nom de la ressource pour ne pas masquer les autres.
param tags object
param zoneName string
param recordNames array
param ipAddress string
param vnetIds array

resource zone 'Microsoft.Network/privateDnsZones@2024-06-01' = {
  name: zoneName
  location: 'global'
  tags: tags
}

resource records 'Microsoft.Network/privateDnsZones/A@2024-06-01' = [
  for record in recordNames: {
    parent: zone
    name: record
    properties: {
      ttl: 300
      aRecords: [
        {
          ipv4Address: ipAddress
        }
      ]
    }
  }
]

module links 'private-dns-links.bicep' = {
  name: 'dns-links-${uniqueString(zoneName)}'
  params: {
    tags: tags
    zoneName: zone.name
    vnetIds: vnetIds
  }
}
