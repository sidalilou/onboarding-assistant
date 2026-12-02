// ENVIRONNEMENT DE TEST UNIQUEMENT — simulation de la landing zone du client pour éprouver le mode entreprise.
// Ne pas déployer chez le client : son hub, son pare-feu et ses zones DNS existent déjà.
//
// Contenu (groupe rg-poc-onb-hubtest-<name>) :
// - hub VNet + Azure Firewall Basic (filtrage FQDN sortant, journaux dédiés dans Log Analytics) ;
// - zones DNS privées centrales privatelink.* (mode PRIVATE_DNS_ZONES_MODE=existing du spoke) ;
// - faux « site » : VNet appairé au hub seulement, API ITSM fictive (bouchon mock-api) sur un
//   environnement Container Apps interne (HTTPS privé, certificat géré du domaine par défaut, DNS privé).
// Deuxième passe (spokeVnetId renseigné) : appairage hub → spoke, liens DNS vers le spoke,
// et tâche de sonde réseau (Container Apps Job) dans l'environnement Container Apps du spoke.
targetScope = 'subscription'

@maxLength(8)
param name string = 'lab'
param location string
param hubAddressPrefix string = '10.200.0.0/22'
param firewallSubnetPrefix string = '10.200.0.0/26'
param firewallManagementSubnetPrefix string = '10.200.0.64/26'
param siteAddressPrefix string = '10.210.0.0/23'
param siteSubnetPrefix string = '10.210.0.0/27'
@description('Plage du spoke du POC (route retour depuis le site, règles du pare-feu).')
param spokeAddressPrefix string = '10.150.0.0/22'
@description('FQDN autorisés en sortie HTTPS depuis le spoke (règles applicatives du pare-feu).')
param allowedFqdns array
@description('Image de l\'API ITSM fictive (ACR du hub de test). Vide = image d\'attente.')
param siteImage string = ''
@description('Deuxième passe : ID du VNet spoke (appairage retour, liens DNS). Vide = première passe.')
param spokeVnetId string = ''
@description('Deuxième passe : ID de l\'environnement Container Apps du spoke (tâche de sonde). Vide = pas de sonde.')
param spokeAcaEnvironmentId string = ''
@description('Deuxième passe : compte Foundry du spoke (rôle Azure AI User de la sonde pour invoquer l\'agent).')
param spokeFoundryAccountName string = ''
@description('Cibles de la sonde réseau : [{"name","url","expect"}].')
param probeTargets array = []

var prefix = 'poc-onb-hubtest-${name}'
var suffix = take(uniqueString(subscription().id, prefix), 6)
var tags = {
  workload: 'poc-onb'
  purpose: 'test-landing-zone'
  'do-not-use-in-production': 'true'
}
var dnsZoneNames = [
  'privatelink.cognitiveservices.azure.com'
  'privatelink.openai.azure.com'
  'privatelink.services.ai.azure.com'
  'privatelink.azurecr.io'
  'privatelink.vaultcore.azure.net'
  'privatelink.search.windows.net'
  'privatelink.blob.${environment().suffixes.storage}'
]

resource rg 'Microsoft.Resources/resourceGroups@2025-04-01' = {
  name: 'rg-${prefix}'
  location: location
  tags: tags
}

module hub 'modules/hub.bicep' = {
  scope: rg
  name: 'hub'
  params: {
    location: location
    tags: tags
    prefix: prefix
    hubAddressPrefix: hubAddressPrefix
    firewallSubnetPrefix: firewallSubnetPrefix
    firewallManagementSubnetPrefix: firewallManagementSubnetPrefix
    siteAddressPrefix: siteAddressPrefix
    spokeAddressPrefix: spokeAddressPrefix
    allowedFqdns: allowedFqdns
    spokeVnetId: spokeVnetId
  }
}

module site 'modules/site.bicep' = {
  scope: rg
  name: 'site'
  params: {
    location: location
    tags: tags
    prefix: prefix
    suffix: suffix
    siteAddressPrefix: siteAddressPrefix
    siteSubnetPrefix: siteSubnetPrefix
    spokeAddressPrefix: spokeAddressPrefix
    firewallPrivateIp: hub.outputs.firewallPrivateIp
    firewallSubnetPrefix: firewallSubnetPrefix
    hubVnetName: 'vnet-${prefix}'
    image: siteImage
    logAnalyticsWorkspaceId: hub.outputs.logAnalyticsId
  }
}

module dns 'modules/central-dns.bicep' = {
  scope: rg
  name: 'central-dns'
  params: {
    tags: tags
    zoneNames: dnsZoneNames
    // Domaine attribué par la plateforme à l'environnement interne : connu seulement au déploiement.
    #disable-next-line what-if-short-circuiting
    siteZoneName: site.outputs.defaultDomain
    siteStaticIp: site.outputs.staticIp
    vnetIds: concat([hub.outputs.vnetId, site.outputs.vnetId], empty(spokeVnetId) ? [] : [spokeVnetId])
  }
}

module probe 'modules/probe-job.bicep' = if (!empty(spokeAcaEnvironmentId)) {
  scope: resourceGroup(split(spokeAcaEnvironmentId, '/')[4])
  name: 'netprobe-job'
  params: {
    location: location
    tags: tags
    environmentId: spokeAcaEnvironmentId
    accountName: spokeFoundryAccountName
    targets: probeTargets
  }
}

output HUB_RESOURCE_GROUP string = rg.name
output HUB_VNET_RESOURCE_ID string = hub.outputs.vnetId
output HUB_FIREWALL_PRIVATE_IP string = hub.outputs.firewallPrivateIp
output HUB_FIREWALL_NAME string = hub.outputs.firewallName
output HUB_LOG_ANALYTICS_CUSTOMER_ID string = hub.outputs.logAnalyticsCustomerId
output PRIVATE_DNS_ZONES_RESOURCE_GROUP_ID string = rg.id
output SITE_ACR_NAME string = site.outputs.registryName
output SITE_ITSM_URL string = site.outputs.url
output PROBE_JOB_NAME string = empty(spokeAcaEnvironmentId) ? '' : probe!.outputs.jobName
