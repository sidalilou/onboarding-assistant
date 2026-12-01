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
| Sortie | Route `0.0.0.0/0` vers le pare-feu du hub (`hubFirewallPrivateIp`) sur les sous-réseaux agent, APIM et Container Apps |
| DNS | Serveurs du hub (`dnsServers`) ; zones `privatelink.*` créées, centrales (`existing`) ou posées par Azure Policy (`policy`) |
| Foundry | Accès public coupé, endpoint privé, Agent Host injecté dans `snet-agent` (délégation `Microsoft.App/environments`) |
| Données | Endpoints privés AI Search, Container Registry (Premium) et Key Vault ; authentification Entra uniquement |
| Secrets | Key Vault : clé HMAC d'APIM, clé du pont Copilot, secret client Work IQ (mode direct) ; l'identité d'agent ne lit que ces deux derniers secrets |
| Journaux | Paramètres de diagnostic de toutes les ressources vers Log Analytics |

### Flux sortants à autoriser sur le pare-feu du hub

Depuis `snet-agent` (sans inspection TLS) : `login.microsoftonline.com`, `*.login.microsoftonline.com`,
`*.login.microsoft.com`, `*.identity.azure.net` (ou balise `AzureActiveDirectory`), `login.botframework.com`,
`smba.trafficmanager.net` (réponses vers Teams), `*.in.applicationinsights.azure.com`, `settings.sdk.monitor.azure.com`,
`agent365.svc.cloud.microsoft` (observabilité Agent 365). Depuis `snet-apim` : l'API sur site en TCP 443 uniquement.
Un refus sur `smba.trafficmanager.net` se traduit par des messages reçus sans réponse visible : vérifier d'abord les
journaux du pare-feu.

Work IQ en mode direct (`WORKIQ_MODE=direct`), en HTTPS 443 :

| Source | Destination | Usage |
| --- | --- | --- |
| `snet-agent` | `login.microsoftonline.com` | Rafraîchissement du jeton délégué (client confidentiel) |
| `snet-agent` | `workiq.svc.cloud.microsoft` | Serveur MCP Work IQ (recherche, lecture d'agenda) |
| `snet-agent` | `agent365.svc.cloud.microsoft` | Serveur MCP Agenda (créneaux communs, invitation) |
| `snet-aca` | `login.microsoftonline.com` | Échange du code d'autorisation (page de connexion du serveur MCP) |
| `snet-aca` | Endpoint privé Foundry | Relais du jeton chiffré par l'invocation `copilot_bridge` (déjà ouvert pour le pont) |
| Postes des utilisateurs | Entrée du serveur MCP (`/workiq/login`, `/workiq/callback`) | Page de connexion ouverte depuis la carte Teams ; avec `mcpInternalOnly`, l'exposer par la passerelle d'entrée du client |
| Postes des utilisateurs | `login.microsoftonline.com` | Connexion Entra (déjà ouvert pour Microsoft 365) |

Aucune inspection TLS sur ces flux. Le jeton délégué n'est jamais stocké en clair : refresh token chiffré
(AES-GCM) dans le stockage de l'agent, secret client dans Key Vault (lecture limitée à l'identité d'agent et à
l'identité du serveur MCP, sur ce seul secret).

### Fonctions indisponibles ou limitées en mode isolé (Microsoft Learn, novembre 2026)

- **Outil Work IQ des toolboxes Foundry** : non pris en charge dans un projet isolé. Work IQ reste disponible par
  le mode direct (appel depuis le code de l'agent avec le jeton délégué de l'utilisateur, flux ci-dessus).
- **Outils Foundry sortant par le VNet** (MCP, OpenAPI, A2A) : exigent un capability host au niveau du projet.
- **Registre privé** : pris en charge pour les projets créés après le 25/06/2026 uniquement.
- **Plan de données** : `azd deploy`, l'indexation AI Search et l'administration de l'agent se font depuis le réseau.

## Exposition côté Teams / M365 (entrant)

- Le canal Teams / Microsoft 365 Copilot (Bot Service) appelle le point d'activité de l'agent **depuis Internet**.
  Les options d'accès privé de la ressource Bot ne concernent que Direct Line, pas Teams ni Copilot.
- Avec un compte Foundry privé, la publication depuis le portail peut échouer (403) ; le manifeste téléchargé
  s'importe dans le centre d'administration Microsoft 365. Learn confirme que la publication reste possible avec
  l'accès public désactivé, moyennant cette configuration supplémentaire.
- **Chaîne d'entrée retenue** : entrée HTTPS du client (Application Gateway/WAF ou DNAT du pare-feu, nom de domaine et
  certificat du client) → APIM interne, API `bot` (`apimBotIngressBackendUrl`, `apimBotAppId`) qui valide le jeton
  Bot Framework (signature, émetteur `https://api.botframework.com`, audience = App ID du bot) → endpoint privé
  Foundry. Le point de terminaison de messagerie de la ressource Bot est ensuite remplacé par
  `APIM_BOT_MESSAGING_ENDPOINT` exposé sous le domaine du client.
- Alternative si l'équipe sécurité l'accepte : accès public du compte limité à des plages IP
  (`enable_m365_public_endpoint`, route Activity uniquement, sans Private Link).
- Recommandation : mode démo tant que l'API sur site n'est pas exposée ; mode entreprise sur un **nouveau compte
  Foundry** (décision à prendre avant la création, cf. `infra/README.md` et ADR-005).
