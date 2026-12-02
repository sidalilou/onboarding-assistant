# Connectivité Azure → API de ticketing sur site

## Situation actuelle (constat)

- L'API de ticketing est hébergée sur IIS, authentification Windows + jeton CSRF (`X-CSRF-TOKEN` + cookie),
  écoute en **HTTP sur la boucle locale `127.0.0.1:8080`**.
- Elle n'est **pas joignable depuis Azure** : ni le hosted agent Foundry, ni APIM ne peuvent l'appeler en l'état.
- Le POC phase 1 fonctionne donc avec un bouchon / une API de démonstration ; `TICKETING_API_BASE_URL` pointe par
  défaut sur `http://127.0.0.1:8080` (développement local uniquement).

## Cible phase 2

```mermaid
flowchart LR
  U[Utilisateur Teams / M365 Copilot] -->|Activity| BS[Canal Teams / Bot Service]
  BS -->|HTTPS public filtré IP| HA[Hosted agent Foundry]
  HA -->|HTTPS + jeton Entra identité d'agent| APIM[APIM phase 2]
  APIM -->|HTTPS + jeton MI ou mTLS + en-têtes signés| HUB[Hub réseau Client / pare-feu]
  HUB -->|VPN / ExpressRoute| API[API ticketing sur site HTTPS]
```

### Prérequis côté site (Client)

1. **HTTPS** : publier l'API sur une interface routable (plus seulement `127.0.0.1`) avec un certificat valide
   émis par une AC reconnue par APIM (AC publique, ou AC interne chargée dans APIM en tant que certificat d'AC).
2. **DNS** : un nom résolvable depuis Azure (zone privée Azure liée au VNet APIM ou résolveur DNS privé avec
   transfert conditionnel vers les DNS du site). Le nom doit correspondre au certificat.
3. **Authentification serveur à serveur** : APIM ne sait pas faire d'authentification Windows/Kerberos. L'API doit
   accepter un jeton Entra (identité managée APIM) ou mTLS, et exempter ce flux du contrôle CSRF
   (voir `../decisions/ADR-004-auth-passerelle-api.md`).
4. **Identité utilisateur** : l'API doit valider les en-têtes `X-Gateway-User-Oid`, `X-Gateway-Timestamp`,
   `X-Gateway-Request-Id`, `X-Gateway-Signature` (HMAC-SHA256, fenêtre d'horodatage ≤ 5 min, rejeu refusé) et
   n'accepter l'identité utilisateur que de cette source.

### Prérequis réseau

| Élément | Exigence |
| --- | --- |
| APIM | Developer (POC) ou Premium en injection VNet **interne** dans `snet-apim` (défaut `10.150.1.64/27`), NSG et routes posés par `infra/modules/network.bicep` |
| Trajet aller | Sous-réseau APIM → route `0.0.0.0/0` vers le pare-feu du hub → VPN/ExpressRoute → réseau du serveur API, port 443 |
| Trajet retour | Route du réseau sur site vers le préfixe APIM (ou SNAT du pare-feu hub) — sans route retour, la session TCP échoue |
| Pare-feu hub / NVA | Règle explicite : source sous-réseau APIM → destination IP du serveur API, TCP 443 uniquement ; journalisée |
| Pare-feu site | Même règle côté site ; aucune autre ouverture |
| Chevauchement d'adresses | Vérifier que le spoke (défaut `10.150.0.0/22`) ne chevauche aucun plan d'adressage du client ; sinon changer `vnetAddressPrefix` et les préfixes de sous-réseaux |
| Inspection TLS | Si le hub fait de l'inspection TLS, la chaîne de certificat présentée à APIM doit rester valide (ou exempter le flux) |

### Test de bout en bout obligatoire

La connectivité entre réseaux Azure (appairage, routes effectives, Network Watcher) **ne prouve pas** que l'API
sur site répond. Critère d'acceptation :

1. Depuis une ressource du sous-réseau APIM (ou la console de test APIM) : résolution DNS du nom de l'API → IP
   attendue.
2. `GET /api/me` via APIM avec un jeton d'agent valide → `200` et identité attendue côté API.
3. Vérification dans les journaux du pare-feu hub et du serveur IIS que l'appel est passé par le trajet prévu.
4. Test négatif : appel sans jeton → `401` par APIM ; appel direct à l'API sans en-têtes signés → refus par l'API.

## Mode entreprise dans la landing zone du client

Le gabarit Bicep (`infra/`, paramètre `enableNetworkIsolation=true`) crée un spoke raccordé au hub existant ; le
hub, le pare-feu et leurs règles restent gérés par l'équipe réseau du client. Schéma :
[`../architecture/architecture-entreprise.png`](../architecture/architecture-entreprise.png).

| Élément | Mise en œuvre |
| --- | --- |
| Spoke | VNet créé (`vnetAddressPrefix`) ou fourni par la landing zone (`existingVnetResourceId`) |
| Raccordement | Appairage spoke vers hub (`hubVnetResourceId`) ; appairage retour par le client ; passerelle du hub optionnelle (`useHubGateway`) |
| Sortie | Route `0.0.0.0/0` vers le pare-feu du hub (`hubFirewallPrivateIp`) sur les sous-réseaux agent, APIM et Container Apps ; accès sortant implicite désactivé |
| DNS | Serveurs du hub (`dnsServers`) ; zones `privatelink.*` créées, centrales (`existing`) ou posées par Azure Policy (`policy`) |
| Foundry | Accès public coupé, endpoint privé, Agent Host injecté dans `snet-agent` (délégation `Microsoft.App/environments`) |
| Données | Endpoints privés AI Search, Container Registry (Premium), Key Vault et Blob (état de la passerelle ITSM) ; authentification Entra uniquement |
| Serveur MCP | Environnement Container Apps **interne** dans `snet-aca` (IP privée, zone DNS privée du domaine par défaut), passerelle unique vers l'ITSM (ADR-006) |
| Secrets | Key Vault : clé HMAC d'APIM, clé du pont Copilot, secret client Work IQ (mode direct) ; l'identité d'agent ne lit que ces deux derniers secrets |
| Journaux | Paramètres de diagnostic de toutes les ressources vers Log Analytics |

### Flux sortants à autoriser sur le pare-feu du hub

Liste **vérifiée** sur le hub de test (pare-feu Azure Basic, règles applicatives HTTPS, journaux
`AZFWApplicationRule`) : tout le reste est refusé et journalisé. Aucune inspection TLS.

| Source | Destinations (HTTPS 443) | Usage | Constaté |
| --- | --- | --- | --- |
| `snet-agent` | `login.microsoftonline.com`, `*.login.microsoftonline.com`, `login.microsoft.com`, `*.login.microsoft.com`, `*.identity.azure.net` | Jetons de l'identité d'agent, jeton délégué Work IQ | — (jetons servis par la plateforme ; à garder, Learn) |
| `snet-agent` | `*.in.applicationinsights.azure.com`, `*.livediagnostics.monitor.azure.com`, `settings.sdk.monitor.azure.com` | Télémétrie OpenTelemetry | autorisé, journalisé |
| `snet-agent` | `agent365.svc.cloud.microsoft` | Observabilité Agent 365 (désactivable : `a365LoggingEnabled=false`) | autorisé, journalisé |
| `snet-agent` | `workiq.svc.cloud.microsoft` | Work IQ direct (recherche, agenda) | à garder (consentement utilisateur requis pour un appel réel) |
| `snet-agent` | `login.botframework.com`, `api.botframework.com`, `smba.trafficmanager.net` | Réponses Teams (Bot Framework) | à garder (publication Teams non faite dans le test) |
| `snet-aca` | les mêmes FQDN Entra, Azure Monitor, `workiq.svc.cloud.microsoft` | Serveur MCP : identité managée, connexion Work IQ | autorisé, journalisé |
| `snet-aca` | `mcr.microsoft.com`, `*.data.mcr.microsoft.com`, `packages.aks.azure.com`, `acs-mirror.azureedge.net` | Plateforme Container Apps en UDR (Learn « use-azure-firewall ») | autorisé, journalisé |
| `snet-aca` | `*.prod.warm.ingest.monitor.core.windows.net`, `gcs.prod.monitoring.core.windows.net`, `*.prod.microsoftmetrics.com` | Journaux et métriques des nœuds Container Apps | refusés au premier essai, puis autorisés |
| `snet-aca` | Site ITSM, TCP 443 (règle réseau) | Passerelle MCP → ITSM sur site | autorisé, journalisé |

Refus observés sans impact fonctionnel (laissés refusés) : `management.azure.com`,
`<région>.ext.azurecontainerapps.dev`, `*.blob.core.windows.net` (comptes internes de la plateforme), `*.azureedge.net`
(manifestes). Les appels de l'Agent Host vers le modèle, ACR, Key Vault et le Blob ITSM passent par les endpoints
privés et ne traversent pas le pare-feu.

### Résultats des tests de bout en bout (décembre 2026)

Environnement séparé : spoke `10.150.0.0/22` (environnement azd dédié, nouveau compte Foundry) raccordé au hub de test
`infra/test-hub/` (hub `10.200.0.0/22` avec pare-feu Basic, zones DNS centrales, faux site `10.210.0.0/23` joignable
uniquement par le hub). Script : `tools/test-reseau-entreprise.ps1` ; la sonde est une tâche Container Apps placée
dans le sous-réseau du serveur MCP (même route, même DNS), qui invoque aussi l'agent par l'endpoint privé.

| Vérification | Résultat |
| --- | --- |
| Compte Foundry : injection VNet de l'Agent Host (`snet-agent`), `defaultAction=Deny` | OK |
| ACR Premium et Key Vault : accès public coupé ; endpoints privés Foundry, ACR, Key Vault, Blob approuvés | OK |
| DNS privé (zones centrales) : `*.services.ai.azure.com`, `*.cognitiveservices.azure.com`, `*.openai.azure.com`, ACR, Key Vault, Blob → IP de `snet-pe` | OK |
| Serveur MCP interne : `/healthz` sur l'IP privée de l'environnement (`{"mode":"itsm-gateway","persistent":true}`) | OK |
| Sortie Internet : FQDN de la liste autorisés ; `www.example.com`, `pypi.org`, `github.com` refusés (connexion coupée par le pare-feu, ligne `Deny` journalisée) | OK |
| Agent par l'endpoint privé : `pilot_status` (`itsmMode: mcp`, `workiqMode: direct`, `workiqDirect: true`), `knowledge_probe`, `model_probe` | OK |
| Agent → serveur MCP (réseau privé, jeton de l'identité d'agent + en-tête signé) : sonde `itsm_e2e` (RH → technicien → nouvel arrivant, refus attendus) | OK, toutes étapes |
| Work IQ direct : secret lu dans Key Vault (dépendance `GET /secrets/workiq-client-secret`), sortie vers `workiq.svc.cloud.microsoft` autorisée | OK ; appel réel après consentement utilisateur |
| Application Insights : requêtes `invoke_agent`, dépendances `POST /mcp`, Key Vault, stockage d'état | OK |
| Accès public depuis un poste hors réseau | 403 hors fenêtre de déploiement ; 200 pendant la fenêtre `DEPLOYMENT_ALLOWED_IP` |
| Serveur MCP → site ITSM par le hub : DNS privé central → IP du site, HTTPS (certificat vérifié) `200`, ligne `Allow` de la règle réseau 443 dans `AZFWNetworkRule` | OK |

Côté site, deux constats du hub de test : un environnement Container Apps créé sans aucune sortie reste
injoignable (sondes du répartiteur interne en échec, à recréer) ; le pare-feu fait un SNAT systématique vers le site
(comme un hub raccordé par VPN), le site n'a donc pas besoin de route de retour vers le spoke.

Écart à connaître : le premier appel au modèle d'une nouvelle session peut renvoyer `401 Principal does not have access`
pendant la propagation du rôle Azure AI User de l'identité d'agent (attribué par `azd provision`) ; les appels suivants
réussissent.

### Fonctions indisponibles ou limitées en mode isolé (Microsoft Learn, décembre 2026, et constats)

- **Outil Work IQ des toolboxes Foundry** : non pris en charge dans un projet isolé. Work IQ reste disponible par
  le mode direct (appel depuis le code de l'agent avec le jeton délégué de l'utilisateur).
- **Outils Foundry sortant par le VNet** (MCP, OpenAPI, A2A) : exigent un capability host au niveau du projet. Le
  POC n'en dépend pas : l'agent appelle le serveur MCP depuis son code.
- **Construction des images** : `azd deploy` (construction distante) et `az acr build` sont refusés par l'ACR
  privé ; seules les tâches ACR à identité système passent (`tools/deploy-agent-entreprise.ps1`). Constaté.
- **Plan de données** : gestion de l'agent depuis le réseau, ou fenêtre IP tracée sur le seul compte Foundry
  (`DEPLOYMENT_ALLOWED_IP`, « Enabled from selected IP addresses ») refermée ensuite. Un ACR Premium à export interdit
  n'accepte pas de fenêtre IP (`DisableExport_PublicNetworkAccessMustBeDisabled`). Constaté.
- **Page de connexion Work IQ** (`/workiq/login`) : avec un serveur MCP interne, joignable seulement depuis le
  réseau du client (VPN) ou par une entrée HTTPS du client.

## Exposition côté Teams / M365 (entrant)

Microsoft Learn ([Publish agents to Microsoft 365 and Teams by using the REST API](https://learn.microsoft.com/azure/foundry/agents/how-to/publish-copilot-virtual-network),
mis à jour le 21/11/2026) tranche la question **sans APIM** :

- « Microsoft 365 doesn't support private network connectivity for agents and requires the agent endpoints it
  invokes to be routable over the public internet. » Le canal Teams n'utilise jamais Private Link.
- Le réglage `enable_m365_public_endpoint` (configuration du protocole `activity` de l'agent) ouvre une exception
  publique **limitée à la route Activity** : filtrage des IP sources Bot Service / Microsoft 365 géré par Foundry
  (refus par défaut), terminaison TLS par Foundry, puis validation du jeton du canal et du schéma
  `BotServiceRbac` / `BotServiceTenant`. « You don't enable PNA on the Foundry account »  ; les API de gestion et les
  autres protocoles (invocations, responses) restent privés.
- La publication depuis le portail n'est pas prise en charge pour un projet privé : appels REST
  (`PATCH .../agents/<nom>`, puis `POST .../microsoft365/publish`) depuis un client qui atteint l'endpoint privé.
- La sortie (réponses vers Teams) suit les règles du pare-feu : `login.botframework.com`, `smba.trafficmanager.net`.

Conséquences pour le POC :

- La variante « sortie isolée » (injection VNet + accès public authentifié du compte) n'est **pas documentée** comme
  configuration cible : Learn associe l'injection VNet à un accès entrant par endpoint privé. Elle n'est utilisée ici
  que comme fenêtre de déploiement temporaire.
- La chaîne APIM interne + entrée HTTPS du client (paramètres `apimBotIngress*`) n'est plus nécessaire pour Teams ;
  elle reste une option si la sécurité refuse toute exception publique.
- `tools/deploy-agent-entreprise.ps1 -SkipBuild -SkipVersion -PublishPackage <zip>` pose l'exception et télécharge le
  paquet (sans soumission) ; la publication et le test dans Teams restent à faire par l'utilisateur.
- Recommandation : garder le mode démo pour la démonstration du 17 décembre ; mode entreprise sur un **nouveau compte
  Foundry** chez le client (décision avant la création, cf. `infra/README.md` et ADR-005).