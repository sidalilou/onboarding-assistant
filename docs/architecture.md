# Architecture cible du POC

```mermaid
flowchart LR
  U[Collaborateur<br/>Teams / M365 Copilot] -->|Activity| BS[Bot Service<br/>créé à la publication]
  BS -->|Activity natif| HA[Foundry hosted agent<br/>Python · M365 Agents SDK handlers<br/>Microsoft Agent Framework]
  HA -->|Responses API| M[Modèle Foundry]
  HA -->|recherche + citations| K[Connaissances validées<br/>SharePoint / AI Search]
  HA -->|MCP : jeton de l'identité d'agent<br/>+ utilisateur signé HMAC| GW[Microservice MCP<br/>passerelle ITSM · ACA]
  C[Agent déclaratif<br/>Microsoft 365 Copilot] -->|MCP : OAuth délégué| GW
  GW -->|état du bouchon<br/>identité managée| ST[(Blob Storage<br/>NSP ou endpoint privé)]
  GW -->|HTTPS via hub → site<br/>crédential du microservice| API[Outil ITSM sur site]
  GW -.->|copilot_bridge : notifications Teams| HA
  R[Foundry Routine<br/>timer / événement] -->|déclenche| HA
  HA -->|message proactif<br/>référence de conversation| BS
```

## Composants

| Composant | Choix | Statut |
| --- | --- | --- |
| Hébergement agent | Foundry **hosted agent**, Python, protocole **Activity natif** | ADR-001 |
| Canal | Publication Foundry → Teams / M365 Copilot (Bot Service + app Entra + manifeste gérés) | ADR-001 |
| Orchestration | **Microsoft Agent Framework** (outils = opérations collaborateur de l'API) | ADR-001 |
| Handlers | M365 Agents SDK : `on_message` (streaming), `on_card_action` (confirmation), installation (référence de conversation) | ADR-001 |
| Identité | Identité d'agent Entra + `aadObjectId` de l'activité, transmis au microservice MCP dans un en-tête signé ; rôle déterminé par le ticketing | ADR-002, ADR-006 |
| Réseau / API | Microservice MCP (ACA), passerelle unique vers l'ITSM : adaptateur bouchon aujourd'hui, outil ITSM cible ensuite. APIM reste l'alternative (ADR-003/004) | ADR-006 |
| Connaissances | Pilote : 12 pages « Support IT » (`knowledge/`) indexées par `tools/index_knowledge.py` dans AI Search (niveau gratuit, analyseur français, accès RBAC de l'identité de l'agent). Les résultats sans terme commun avec la question sont écartés ; repli sur la base locale validée en cas de panne. Cible : site SharePoint « Support IT » indexé via Foundry IQ (indexeur SharePoint → AI Search), avec les mêmes citations | pilote déployé |
| Déclencheurs | Foundry Routines (GA) pour l'accueil proactif, règle anti-doublon | à valider |
| Canal Copilot (MCP app) | Agent déclaratif Microsoft 365 Copilot → serveur MCP sur ACA (OAuth Entra délégué). Le tableau interactif `ui://onboarding/tableau.html` lit le même ticketing que Teams, dans le microservice ; les actions confirmées sont notifiées dans Teams par le pont `copilot_bridge` (identité managée et HMAC) | pilote déployé |
| Profils du pilote | RH (déclaration, frise, relance, accueil Work IQ), technicien (étapes, retards, file), nouvel arrivant | pilote déployé |
| Work IQ | Agenda (créneaux, invitation) et recherche Microsoft 365 (`ask`) avec les droits délégués de la personne. `WORKIQ_MODE=toolbox` (défaut) : toolboxes Foundry OAuth. `WORKIQ_MODE=direct` : appel MCP depuis le code de l'agent avec le jeton délégué de l'utilisateur (voir ci-dessous) | toolbox : pilote déployé ; direct : à valider dans Teams |
| Function calling Work IQ | Espaces technicien et RH : les questions libres sont traitées par le modèle avec trois fonctions Agent Framework (`search_microsoft365`, `find_meeting_times`, `propose_event`). Aucune fonction n'écrit : `propose_event` produit une carte que la personne confirme. Aucun outil Work IQ pour le nouvel arrivant au-delà de « Bloquer dans mon agenda » | actif par défaut en mode direct (`WORKIQ_FUNCTIONS`) |

## Architecture entreprise (landing zone du client)

![Architecture entreprise](architecture/architecture-entreprise.png)

Source : [`architecture/architecture-entreprise.drawio`](architecture/architecture-entreprise.drawio). Le même gabarit
Bicep produit les deux modes ; le mode entreprise s'active avec `enableNetworkIsolation=true` (voir `infra/README.md`).

| Domaine | Mode démo (défaut) | Mode entreprise |
| --- | --- | --- |
| Réseau | Services publics, authentification Entra seule | Spoke appairé au hub du client, sortie par son pare-feu, DNS privé |
| Foundry | Accès public | Accès public coupé, endpoint privé, Agent Host injecté dans un sous-réseau délégué |
| Données | AI Search et ACR publics | Endpoints privés AI Search, ACR Premium, Key Vault |
| API ITSM | Microservice MCP (bouchon, état Blob dans un périmètre NSP) | Microservice MCP dans le VNet → pare-feu du hub → VPN/ExpressRoute → outil ITSM (APIM interne en alternative) |
| Entrée Teams / Copilot | Point d'activité public de Foundry | Entrée HTTPS du client → APIM interne (jeton Bot Framework validé) → endpoint privé |
| Secrets | Variables d'environnement azd | Key Vault, lecture par l'identité d'agent limitée au secret utile |
| Work IQ | Toolboxes ou mode direct | Mode direct uniquement (outil Work IQ des toolboxes non pris en charge dans un projet isolé, Learn) |

Le projet s'appuie sur le hub, le pare-feu et la connectivité existants du client ; leur révision est hors périmètre.
Les contrôles propres à l'agent (identité d'agent, autorisation par opération dans APIM, permissions déléguées,
accès aux outils, journalisation) sont portés par le gabarit. Détails des flux et prérequis :
`securite/connectivite.md`.

## Passerelle ITSM (microservice MCP)

```mermaid
sequenceDiagram
  participant U as Utilisateur (Teams)
  participant A as Agent hébergé
  participant M as Microservice MCP (ACA)
  participant S as Blob Storage
  participant C as Copilot (agent déclaratif)
  U->>A: action (déclarer, cocher, demander)
  A->>M: tools/call itsm_* (jeton identité d'agent + X-Onboarding-User signé)
  M->>M: appid/oid de l'agent, signature, horodatage, nonce ; rôle depuis le ticketing
  M->>S: lecture / écriture conditionnelle (ETag)
  M-->>A: statut + corps (notes internes retirées hors support)
  C->>M: tableau_onboarding / actions confirmées (jeton délégué, OID du jeton)
  M->>A: copilot_bridge op notify (identité managée + HMAC)
  A-->>U: notification Teams
```

- `ITSM_MODE=mcp` (agent) : les espaces RH, technicien et nouvel arrivant gardent leur code ; le transport httpx
  `McpItsmTransport` (`src/agent/itsm_mcp.py`) traduit chaque route du contrat en un outil `itsm_*` nommé.
  `ITSM_MODE=embedded` (repli) : bouchon dans l'agent, état dans le stockage Foundry.
- Le microservice (`mcp-server/onboarding_mcp/`) : `auth.py` (jetons délégués et d'agent), `agent_auth.py`
  (en-tête signé, anti-rejeu), `gateway.py` (outils `itsm_*`, matrice des rôles, vues Copilot),
  `itsm.py` (adaptateurs ITSM), `case_store.py` (Blob, Cosmos DB ou mémoire pour les tests).
- Matrice : collaborateur (session, catégories, ses tickets, création, commentaire public) ; RH (+ annuaire,
  déclaration d'arrivée) ; technicien (toutes les opérations, `support=true`, notes internes, réinitialisation de
  démo). Compte hors pilote : aucun droit.
- Sonde de bout en bout : invocation `itsm_e2e` (RH → technicien → nouvel arrivant, idempotence, refus attendus,
  réinitialisation). `pilot_status` indique `itsmMode`.

## Work IQ en mode direct (sans toolbox)

```mermaid
sequenceDiagram
  participant U as Utilisateur (Teams)
  participant A as Agent hébergé
  participant M as Serveur MCP (ACA)
  participant E as Entra ID
  participant W as Work IQ / Agenda (MCP)
  U->>A: question (espace technicien ou RH)
  A-->>U: carte « Autoriser Work IQ » (lien /workiq/login, state signé lié à l'OID, 10 min)
  U->>M: /workiq/login?state=...
  M->>E: authorize (code + PKCE S256)
  E->>M: /workiq/callback?code=...
  M->>E: code → jetons (client confidentiel)
  M->>A: copilot_bridge op workiq_token (HMAC + identité managée, refresh token chiffré)
  U->>A: « Réessayer »
  A->>E: refresh token → jeton d'accès délégué
  A->>W: tools/call (Authorization: Bearer jeton de l'utilisateur)
```

Choix du jeton (Microsoft Learn, décembre 2026). La connexion OAuth d'une ressource Azure Bot (OAuthCard, SSO,
service de jetons Bot Framework) suppose que le code du bot s'authentifie auprès du service de jetons avec
l'identité de l'application du bot. Dans un agent hébergé Foundry, le code n'obtient que des jetons de l'identité
d'agent par le service de jetons de l'hébergement et ne détient jamais l'identifiant de l'application ; aucune
documentation Learn ne décrit le flux de connexion utilisateur du M365 Agents SDK pour un agent hébergé publié
via BotServiceRbac. Le POC a par ailleurs constaté l'échec des connexions `UserEntraToken` dans Teams. Le flux
retenu est donc un code d'autorisation avec PKCE maîtrisé de bout en bout :

- `state` signé (HMAC, sous-clé dérivée de la clé du pont), lié à l'OID et au tenant du tour Teams vérifié,
  expirant après 10 minutes, nonce à usage unique consommé par l'agent ;
- vérificateur PKCE dérivé du `state` : aucun stockage côté serveur MCP ;
- au retour, le compte connecté doit être celui du `state` (OID et tenant), sinon refus ;
- refresh token chiffré (AES-GCM, OID en données associées) dès le serveur MCP, stocké tel quel dans le
  stockage Foundry de l'agent, utilisable seulement avec le secret client (Key Vault en mode entreprise) ;
- jetons d'accès en mémoire jusqu'à expiration ; `invalid_grant` efface le jeton et redemande la connexion.

Le jeton reste celui de l'utilisateur (permissions déléguées `WorkIQ.*`, `McpServers.Calendar.All`) ; aucune
permission applicative n'est demandée.

## Parcours du premier jalon

1. « Où en est mon arrivée ? » → `GET /api/tickets` puis `GET /api/tickets/{id}` → avancement réel (`done/total`) et prochaine étape.
2. « J'ai besoin de… » → `GET /api/categories` → **carte brouillon** → clic « Confirmer » → `POST /api/tickets` (clé d'idempotence) → référence affichée seulement si succès.
3. Remise du PC → les RH proposent un créneau (`POST /api/tickets/{id}/handover`, statut `proposed`, affiché
   comme **proposé**) ; seul le clic du nouvel arrivant (`POST .../handover/response`) ou les RH pour lui, accord
   oral tracé, le font passer à `accepted` ; l'invitation Outlook n'est créée qu'ensuite.

## Streaming

- Streaming canal via les helpers du SDK (mises à jour de statut, morceaux de texte, message final) : conversations **1:1 uniquement**.
- Pas de citations natives en mode Activity : les sources sont rendues dans le texte ou dans une Adaptive Card.

## Garde-fous

- Le modèle n'appelle jamais les outils `itsm_*` : seul le code de l'agent les appelle, au nom de l'utilisateur du tour Teams vérifié.
- Le paramètre `support` et le champ `internal` sont refusés par le microservice hors rôle technicien.
- Aucune action d'écriture sans confirmation explicite de l'utilisateur.
- Données fictives uniquement ; aucune ressource payante sans validation.

## Repli

Si un appel **délégué au nom de l'utilisateur** (OBO) devient obligatoire, basculer vers
M365 Agents SDK hébergé en Container Apps + Bot Service propre (connexion OAuth/SSO). Les handlers
restent identiques : la migration est peu coûteuse.
