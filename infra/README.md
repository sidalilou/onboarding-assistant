# Infrastructure Azure du POC (Bicep + azd)

> **Aucun déploiement sans validation explicite.** `azd provision` / `azd up` créent des ressources payantes.
> Le mode entreprise a été déployé et testé de bout en bout (décembre 2026) dans un environnement séparé raccordé
> à un hub simulé (`test-hub/`) : voir « Mode entreprise : ce qui a été vérifié » ci-dessous.

Deux modes partagent le même gabarit :

- **démo** (défaut) : ressources publiques, authentification Entra uniquement, clés locales désactivées ;
- **entreprise** (`ENABLE_NETWORK_ISOLATION=true`) : spoke raccordé au hub du client, compte Foundry privé avec
  injection VNet de l'Agent Host, endpoints privés, DNS privé, serveur MCP interne (passerelle ITSM), sortie par le
  pare-feu du hub ; APIM interne en option.
  Schéma : [`../docs/architecture/architecture-entreprise.png`](../docs/architecture/architecture-entreprise.png).

## Contenu

| Fichier | Rôle |
| --- | --- |
| `main.bicep` | Orchestrateur (portée abonnement), groupe `rg-poc-onb-<env>`, sorties azd |
| `main.parameters.json` | Paramètres mappés sur les variables d'environnement azd |
| `bicepconfig.json` | Linter strict (règles de sécurité en erreur) |
| `tests/*.bicepparam` | Jeux de paramètres de validation (démo, entreprise), valeurs fictives |
| `modules/monitoring.bicep` | Log Analytics (30 j, plafond 1 Go/j, accès par ressource) + Application Insights |
| `modules/network.bicep` | Spoke : sous-réseaux agent / endpoints privés / APIM / Container Apps, NSG, route vers le pare-feu du hub, appairage ; ou VNet existant de la landing zone |
| `modules/private-dns*.bicep` | Zones `privatelink.*` (création ou zones centrales), zones dédiées APIM interne et Container Apps interne |
| `modules/private-endpoint.bicep` | Endpoint privé générique + groupe de zones DNS |
| `modules/foundry.bicep` | Compte Foundry (AIServices) + projet + connexion App Insights ; accès public coupé et injection VNet en mode entreprise |
| `modules/model-deployment.bicep` | Déploiement de modèle (défaut `gpt-6.2-sol`, GlobalStandard, capacité 10) |
| `modules/acr.bicep` | Container Registry : Basic public (démo) ou Premium privé, export interdit (entreprise) |
| `modules/acr-connection.bicep` | Connexion du projet vers l'ACR (identité managée du projet) |
| `modules/keyvault.bicep` | Key Vault RBAC, purge protégée ; secret du pont Copilot (option) |
| `modules/search.bicep` | AI Search (option), RBAC uniquement |
| `modules/identity-rbac.bicep` | RBAC au plus juste (projet, déployeur, identité d'agent) |
| `modules/apim.bicep` | APIM : 6 opérations collaborateur ; interne en mode entreprise ; entrée Bot Service (option) |
| `modules/mcp-server.bicep` | Serveur MCP sur Container Apps (option), identité managée, secret lu dans Key Vault ; passerelle ITSM (compte Blob de l'état, une réplique) |
| `acr-build-task.yaml` | Tâche ACR (identité système) pour construire les images dans le registre privé |
| `test-hub/` | **Test uniquement** : hub simulé (pare-feu Basic, zones DNS centrales, faux site ITSM) et sonde réseau |
| `apim/policies/*.xml` | Politiques APIM (JWT, liste blanche, refus `support`/`internal`, en-têtes signés, débit, jeton Bot Framework) |
| `../ps-rule.yaml` | Configuration PSRule for Azure |

## Nommage

Préfixe `poc-onb-<env>` (`AZURE_ENV_NAME`, 12 caractères max) + suffixe déterministe de 6 caractères pour les
noms globalement uniques : `rg-poc-onb-<env>`, `poc-onb-<env>-ais-<sfx>`, `poc-onb-<env>-proj`, `log-/appi-poc-onb-<env>`,
`crpoconb<env><sfx>`, `kv-poc-onb-<env>-<sfx>`, `srch-poc-onb-<env>-<sfx>`, `apim-poc-onb-<env>-<sfx>`,
`vnet-poc-onb-<env>`, `cae-poc-onb-<env>`, `ca-mcp-<env>`, `pe-poc-onb-<env>-<service>`.

## Paramètres

### Communs

| Paramètre | Défaut | Variable azd | Effet |
| --- | --- | --- | --- |
| `ticketingApiBaseUrl` | `http://127.0.0.1:8080` | `TICKETING_API_BASE_URL` | URL utilisée par l'agent quand APIM n'est pas déployé |
| `deployKeyVault` | `false` | `DEPLOY_KEY_VAULT` | Key Vault (forcé si APIM ou mode entreprise) |
| `storeCopilotBridgeKeyInVault` | `false` | `COPILOT_BRIDGE_KEY_IN_VAULT` | Stocke `COPILOT_BRIDGE_KEY` dans Key Vault (secret `copilot-bridge-key`) |
| `deploySearch` | `false` | `DEPLOY_SEARCH` | Service AI Search (basic) ; sinon `AZURE_SEARCH_ENDPOINT` est repris tel quel |
| `agentPrincipalId` | `''` | `AGENT_IDENTITY_PRINCIPAL_ID` | Rôles runtime de l'identité d'agent (lecture de l'index, lecture du seul secret du pont) |
| `deployApim` | `false` | `DEPLOY_APIM` | APIM phase 2 + Key Vault |
| `apimSku` | `Developer` | `APIM_SKU` | Developer ou Premium en mode entreprise (injection VNet interne) |
| `apimGatewayHmacKey` | `''` | `APIM_GATEWAY_HMAC_KEY` | Clé HMAC (base64 ≥ 32 octets), **obligatoire avant `deployApim=true`** |
| `deployMcpServer` | `false` | `DEPLOY_MCP_SERVER` | Serveur MCP sur Container Apps ; `MCP_SERVER_IMAGE`, `MCP_API_CLIENT_ID`, `MCP_AGENT_INVOCATIONS_URL` |
| `deployItsmGateway` | `false` | `ITSM_GATEWAY` | Passerelle ITSM sur le serveur MCP (ADR-006) : compte Blob de l'état (endpoint privé en mode entreprise) |
| `mcpUserAliases` | `''` | `MOCK_USER_ALIASES` | Alias fictifs du pilote repris par le serveur MCP (`MCP_USER_ALIASES`) |
| `agentClientId` | `''` | `AGENT_IDENTITY_CLIENT_ID` | Identité d'agent autorisée sur les outils `itsm_*` (`AGENT_APP_IDS`) |

### Mode entreprise

| Paramètre | Défaut | Variable azd | Effet |
| --- | --- | --- | --- |
| `enableNetworkIsolation` | `false` | `ENABLE_NETWORK_ISOLATION` | Active tout le mode entreprise. **À décider avant la création du compte Foundry** |
| `existingVnetResourceId` | `''` | `EXISTING_VNET_RESOURCE_ID` | Spoke fourni par la landing zone (sous-réseaux `snet-agent`, `snet-pe`, et `snet-apim`/`snet-aca` si utilisés, déjà créés avec NSG et routes) |
| `vnetAddressPrefix` | `10.150.0.0/22` | — | Plage du spoke créé ici ; à aligner sur le plan d'adressage du client |
| `agentSubnetPrefix` | `10.150.0.0/24` | — | Sous-réseau délégué `Microsoft.App/environments`, un seul compte Foundry |
| `privateEndpointSubnetPrefix` | `10.150.1.0/26` | — | Endpoints privés (jamais dans `192.168.0.0/24`, plage interne des hosted agents) |
| `apimSubnetPrefix` / `acaSubnetPrefix` | `10.150.1.64/27` / `10.150.2.0/27` | — | APIM interne / environnement Container Apps |
| `hubVnetResourceId` | `''` | `HUB_VNET_RESOURCE_ID` | Appairage spoke vers hub (l'appairage retour est posé par l'équipe réseau) |
| `hubFirewallPrivateIp` | `''` | `HUB_FIREWALL_PRIVATE_IP` | Route `0.0.0.0/0` vers le pare-feu du hub sur les sous-réseaux sortants |
| `useHubGateway` | `false` | — | Utilise la passerelle VPN/ExpressRoute du hub (transit autorisé côté hub) |
| `dnsServers` | `[]` | — | Résolveur DNS privé ou proxy DNS du pare-feu du hub |
| `privateDnsZonesMode` | `create` | `PRIVATE_DNS_ZONES_MODE` | `create` (zones dans le groupe du POC), `existing` (zones centrales), `policy` (Azure Policy du client) |
| `existingPrivateDnsZonesResourceGroupId` | `''` | `PRIVATE_DNS_ZONES_RESOURCE_GROUP_ID` | Groupe des zones centrales (mode `existing`) |
| `privateDnsZoneLinkVnetIds` | `[]` | — | VNets supplémentaires liés aux zones créées (ex. VNet du résolveur DNS) |
| `apimBotIngressBackendUrl` / `apimBotAppId` | `''` | `APIM_BOT_INGRESS_BACKEND_URL` / `APIM_BOT_APP_ID` | API d'entrée Bot Service sur APIM (voir `docs/securite/connectivite.md`) |
| `mcpInternalOnly` | `false` | `MCP_INTERNAL_ONLY` | Environnement Container Apps **interne** (IP privée de `snet-aca`, zone DNS privée du domaine par défaut) ; l'Agent Host l'atteint par le spoke. Changer ce choix recrée l'environnement |
| `deploymentAllowedIp` | `''` | `DEPLOYMENT_ALLOWED_IP` | Fenêtre de déploiement : IP/CIDR admise sur le point public du compte Foundry (« Enabled from selected IP addresses »). **Vider puis `azd provision` après le déploiement** |
| `workiqClientId` | `''` | `WORKIQ_CLIENT_ID` | Work IQ direct : application Entra déléguée ; active la page de connexion du serveur MCP |
| `storeWorkiqClientSecretInVault` / `workiqClientSecret` | `false` / `''` | `WORKIQ_CLIENT_SECRET_IN_VAULT` / `WORKIQ_CLIENT_SECRET` | Secret client stocké dans Key Vault (`workiq-client-secret`) |
| `workiqAuthBaseUrl` | `''` | `WORKIQ_AUTH_BASE_URL` | URL de la page de connexion si le serveur MCP n'est pas déployé par ce gabarit |

Ressources ajoutées en mode entreprise : spoke et NSG (ou VNet existant), endpoints privés Foundry, ACR, Key Vault et
AI Search, zones DNS privées, ACR Premium, Key Vault, APIM interne si `deployApim`, zone DNS privée de la passerelle APIM.

## Sorties (→ `azd env get-values`)

`FOUNDRY_PROJECT_ENDPOINT`, `MODEL_DEPLOYMENT_NAME`, `TICKETING_API_BASE_URL`, `APPLICATIONINSIGHTS_CONNECTION_STRING`
(lues par le code de l'agent), `AZURE_AI_PROJECT_ENDPOINT`, `AZURE_AI_ACCOUNT_NAME`, `AZURE_AI_PROJECT_NAME`,
`AZURE_CONTAINER_REGISTRY_NAME/ENDPOINT/RESOURCE_ID`, `AZURE_RESOURCE_GROUP`, `AZURE_TENANT_ID`, `AZURE_SEARCH_ENDPOINT`,
`AZURE_APPLICATION_INSIGHTS_RESOURCE_ID`, `AZURE_LOG_ANALYTICS_WORKSPACE_RESOURCE_ID`, `APIM_GATEWAY_URL`,
`APIM_BOT_MESSAGING_ENDPOINT`, `AZURE_KEY_VAULT_NAME`, `COPILOT_BRIDGE_KEY_SECRET_URI`, `AZURE_VNET_ID`, `MCP_SERVER_URL`,
`WORKIQ_AUTH_BASE_URL`, `WORKIQ_CLIENT_ID`, `WORKIQ_CLIENT_SECRET_SECRET_URI`, `ITSM_STORAGE_ACCOUNT_ID`.
Aucune sortie ne contient de secret : la clé du pont est exposée sous forme d'URI Key Vault, lue au démarrage par
l'agent avec son identité (`src/agent/secret_store.py`).

## Validation (sans déploiement)

```powershell
az bicep upgrade                              # Bicep >= 0.49 (types des API 2026)
az bicep lint  --file infra/main.bicep        # linter strict : aucune erreur, aucun avertissement
az bicep build-params --file infra/tests/entreprise.bicepparam --stdout > $null
Install-Module PSRule.Rules.Azure -Scope CurrentUser
Invoke-PSRule -InputPath infra/tests/ -Outcome Fail   # configuration : ps-rule.yaml
python tools/anonymization_guard.py --all
# Sans création de ressource (abonnement requis) :
az deployment sub what-if --location <region> --template-file infra/main.bicep --parameters infra/tests/entreprise.bicepparam
```

Versions d'API : versions GA récentes (Foundry `2026-09-01`, réseau `2025-07-01`, Key Vault `2026-02-01`,
ACR `2025-11-01`, AI Search `2025-05-01`, Container Apps `2025-07-01`, Log Analytics `2025-07-01`). Seule exception :
`Microsoft.Insights/diagnosticSettings@2021-05-01-preview`, unique version qui accepte `categoryGroup` (la version
GA `2016-09-01` ne la connaît pas).

## Analyse IaC

PSRule for Azure (1.47, deux jeux de paramètres) : 375 règles réussies, 20 écarts, tous assumés pour un POC :

| Règle | Ressource | Justification |
| --- | --- | --- |
| `Azure.AI.PublicAccess`, `Azure.AI.PrivateEndpoints`, `Azure.ACR.MinSku`, `Azure.ACR.ExportPolicy` | démo | Mode démo public par conception ; corrigés en mode entreprise |
| `Azure.ACR.GeoReplica`, `Azure.Log.Replication`, `Azure.APIM.MultiRegion`, `Azure.APIM.AvailabilityZone`, `Azure.ContainerApp.AvailabilityZone`, `Azure.ContainerApp.MinReplicas`, `Azure.Search.QuerySLA`, `Azure.Search.IndexSLA` | toutes | Disponibilité multi-zones ou multi-régions hors budget du POC |
| `Azure.AppInsights.LocalAuth` | App Insights | La plateforme Foundry injecte une chaîne de connexion dans les hosted agents |
| `Azure.APIM.EncryptValues` | APIM | Les valeurs nommées non secrètes (tenant, audiences) restent en clair ; la clé HMAC est une référence Key Vault |
| `Azure.APIM.PolicyBase` | APIM | `forward-request` explicite (délai, pas de redirection) à la place de `<base />` |
| `Azure.APIM.DefenderCloud` | APIM | Defender for APIs s'active au niveau de l'abonnement du client |
| `Azure.ContainerApp.RestrictIngress` | MCP | Microsoft 365 Copilot appelle depuis Internet ; filtrage IP possible avec `mcpAllowedIpRanges` |

Checkov (bicep et ARM) a aussi été exécuté : ses constats restants viennent de valeurs conditionnelles qu'il ne
sait pas évaluer (accès public coupé seulement en mode entreprise) ou des mêmes choix de disponibilité.

## Décisions et contraintes à connaître

1. **Isolation réseau décidée à la création du compte Foundry.** L'injection VNet de l'Agent Host
   (`networkInjections`, sous-réseau délégué `Microsoft.App/environments`, /27 minimum, /24 conseillé, même région,
   un compte par sous-réseau) ne peut pas être ajoutée après coup : changer d'avis = recréer le compte, puis le purger
   avant de réutiliser le sous-réseau. Plages acceptées : RFC 1918 ou RFC 6598 ; `10.0.0.0/8` est accepté dans toutes
   les régions du service. Gabarit de référence : `microsoft-foundry/foundry-samples`, scénario `11-private-network-basic-vnet`.
2. **Basic Agent Setup.** Pas de Cosmos DB / Storage / AI Search BYO ni de capability host explicite (conforme au
   gabarit 11). Les outils Foundry qui sortent par le VNet (MCP, OpenAPI, A2A) exigent un capability host au niveau du
   projet : à ajouter seulement si ces outils sont utilisés. Les appels HTTP du code de l'agent (APIM) sortent
   directement par le sous-réseau délégué.
3. **Publication Teams / Microsoft 365 avec un compte privé.** Sans APIM ni entrée HTTPS du client : Foundry ouvre
   une exception publique limitée à la route Activity (`enable_m365_public_endpoint`, filtrage des IP sources Bot
   Service / Microsoft 365 géré par Foundry, jeton Bot Service et `BotServiceRbac`/`BotServiceTenant` toujours
   vérifiés). Publication par l'API REST depuis le réseau (le portail ne publie pas un projet privé). Voir
   `docs/securite/connectivite.md` (sources Learn) et `tools/deploy-agent-entreprise.ps1 -PublishPackage`.
4. **Work IQ par le mode direct en mode entreprise.** Learn indique que l'outil Work IQ des toolboxes n'est pas pris
   en charge dans un projet Foundry isolé. L'agent appelle donc Work IQ depuis son code (`WORKIQ_MODE=direct`) avec
   le jeton délégué de l'utilisateur ; paramètres `workiqClientId`, `storeWorkiqClientSecretInVault`,
   `workiqClientSecret` (secret `workiq-client-secret`, lu par l'identité d'agent et le serveur MCP).
5. **ACR privé (vérifié).** Pris en charge pour les projets Foundry créés après le 25/06/2026 : l'Agent Host tire
   l'image par l'endpoint privé. En revanche `azd deploy` (`remoteBuild`) et `az acr build` échouent
   (`client with IP ... is not allowed access`) : le contournement `networkRuleBypassAllowedForTasks` ne vaut que
   pour les **tâches ACR authentifiées par leur identité système**. `tools/deploy-agent-entreprise.ps1` crée cette
   tâche (`acr-build-task.yaml`, rôle AcrPush), construit les images et crée la version de l'agent par l'API Foundry.
   Une fenêtre IP sur un ACR Premium à export interdit est refusée (`DisableExport_PublicNetworkAccessMustBeDisabled`).
6. **Plan de données privé.** Une fois l'accès public coupé, la gestion de l'agent (versions, invocations,
   publication) se fait depuis le réseau (agent de build auto-hébergé, poste en VPN, Bastion). À défaut, fenêtre
   tracée `DEPLOYMENT_ALLOWED_IP` : le compte passe en « Enabled from selected IP addresses » pour cette seule IP,
   les endpoints privés restent ; la vider puis relancer `azd provision` referme l'accès (`publicNetworkAccess=Disabled`).
7. **Pare-feu du hub.** Liste vérifiée (journaux `AZFWApplicationRule`) dans `docs/securite/connectivite.md` et
   `test-hub/lab.bicepparam` ; sans inspection TLS. APIM interne garde une route directe pour son plan de contrôle
   (balise `ApiManagement`).
8. **RBAC de l'identité d'agent après déploiement.** L'identité d'agent Entra est créée au déploiement du hosted agent ;
   renseigner `AGENT_IDENTITY_PRINCIPAL_ID` / `AGENT_IDENTITY_CLIENT_ID` puis relancer `azd provision` pour ses rôles
   (Azure AI User sur le compte pour le modèle, lecture de l'index, lecture des seuls secrets du pont et de Work IQ,
   autorisation sur la passerelle ITSM), et `apimAllowedClientAppIds` côté APIM. Le déployeur a besoin du rôle « Foundry Project
   Manager » (hors Bicep).
9. **Aucune clé locale.** `disableLocalAuth: true` sur Foundry et AI Search ; Key Vault en RBAC ; ACR sans compte admin.
10. **APIM** : voir `docs/decisions/ADR-004-auth-passerelle-api.md` pour l'authentification passerelle → API sur site
    (APIM ne sait pas faire d'authentification Windows/Kerberos).

## Chaîne d'approvisionnement logicielle

- Images de base épinglées par version et empreinte (`python:3.12.16-slim-trixie@sha256:…`), exécution non root.
- Dépendances Python verrouillées avec empreintes SHA-256 : `requirements-hosted.txt` (agent hébergé) et
  `mcp-server/requirements.lock` (généré depuis `mcp-server/requirements.txt`), installées avec `--require-hashes`.
- `pip-audit` (décembre 2026) : aucune vulnérabilité connue sur les deux verrous ni sur les dépendances de développement.
