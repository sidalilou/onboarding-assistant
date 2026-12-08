# Déploiement pas à pas

Ce guide déploie le POC dans un abonnement Azure et un tenant Microsoft 365 de test. Les étapes 1 à 5
suffisent pour une démonstration dans Teams ; les suivantes ajoutent Work IQ, Microsoft 365 Copilot et
l'agent déclaratif.

## Prérequis

### Postes et outils

| Outil | Version |
| --- | --- |
| Python | 3.12 |
| Azure CLI (`az`) | 2.70 ou plus |
| Azure Developer CLI (`azd`) | 1.36 ou plus, extension `azure.ai.agents` (`azd extension install azure.ai.agents`) |
| PowerShell | 7 |
| Docker | non requis : l'image de l'agent est construite dans Azure Container Registry |

### Azure

- Un abonnement avec le rôle **Owner**, ou **Contributor** et **Role Based Access Control Administrator**
  (le déploiement crée des attributions de rôle).
- Une région où les agents hébergés Foundry et le modèle choisi sont disponibles (voir
  [disponibilité des agents hébergés](https://learn.microsoft.com/azure/foundry/agents/concepts/hosted-agents)).
- Du quota pour le déploiement de modèle déclaré dans `infra/main.bicep` (paramètre `modelName`).

### Microsoft 365

- Un tenant de test où les applications personnalisées Teams sont autorisées pour les testeurs.
- Trois comptes de test : un profil RH, un technicien et un nouvel arrivant.
- Un administrateur (Administrateur général ou Administrateur IA) pour approuver la publication dans le
  tenant et donner les consentements administrateur.
- Pour Work IQ et Microsoft 365 Copilot : licences Microsoft 365 Copilot pour les testeurs et un plan de
  facturation Copilot Credits actif.

## 1. Préparer l'environnement

```powershell
git clone <url-du-dépôt>
cd teams-onboarding-assistant
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev,hosted,workiq]"

az login --tenant <tenant-id>
azd auth login --tenant-id <tenant-id>
azd env new <nom-environnement>
azd env set AZURE_LOCATION <region>
```

## 2. Configurer le pilote

Les valeurs propres à l'environnement sont stockées dans `.azure/<environnement>/.env`, qui n'est pas
versionné. La liste complète des variables est dans [.env.example](../.env.example).

Récupérer les identifiants d'objet (OID) Entra des trois comptes de test :

```powershell
az ad user show --id rh@<domaine> --query id -o tsv
```

Puis :

```powershell
azd env set EMBEDDED_MOCK_API 1
azd env set EXPECTED_TENANT_ID <tenant-id>
azd env set MOCK_USER_ALIASES "<oid-technicien>=support,<oid-nouvel-arrivant>=autre-collaborateur,<oid-rh>=rh"
azd env set COPILOT_BRIDGE_KEY (python -c "import secrets; print(secrets.token_hex(32))")
azd env set TEAMS_TENANT_AUTH 1
```

`MOCK_USER_ALIASES` associe chaque compte à un profil du bouchon ; un compte absent de la liste n'obtient
aucun droit. Le profil RH est facultatif. `COPILOT_BRIDGE_KEY` sert au pont de l'agent déclaratif (étape 9)
et à la signature de l'identité utilisateur vers la passerelle ITSM (étape 9 bis). `EMBEDDED_MOCK_API=1` est le
chemin de repli (bouchon dans l'agent) tant que la passerelle ITSM n'est pas configurée.

## 3. Provisionner et déployer

```powershell
$env:AZURE_DEV_USER_AGENT = 'microsoft_foundry_skill'
azd provision
azd deploy onboarding-assistant
```

`azd provision` crée le compte et le projet Foundry, le déploiement de modèle, le registre de conteneurs,
Application Insights et les attributions de rôle de l'agent. `azd deploy` construit l'image, crée une
nouvelle version de l'agent hébergé et la routine `onboarding-sweep-demo`.

Si `azd deploy` échoue avec une erreur `EOF`, relancer après `$env:GODEBUG = 'http2client=0'`.

Vérifier l'agent avec la sonde intégrée :

```powershell
azd ai agent invoke onboarding-assistant --protocol invocations '{"task":"pilot_status"}'
```

La réponse doit indiquer `twoProfilePilot: true` et, si le profil RH est configuré, `hrProfile: true`, ainsi que
`orchestrationMode: "agentic"` et `agenticDesks: true` (ADR-007).

Orchestration (variables azd, prises en compte au prochain `azd deploy`) :

| Variable | Valeurs | Effet |
| --- | --- | --- |
| `ORCHESTRATION_MODE` | `agentic` (défaut), `legacy` | Agents Harness RH et technicien ; `legacy` revient aux parcours à boutons |
| `NEWCOMER_SPACE` | `0` (défaut), `1` | Réactive l'espace historique et les notifications du nouvel arrivant pendant tout l'onboarding |
| `NEWCOMER_DAY_ONE` | `1` (défaut), `0` | Mode agentique : espace arrivant du jour J (compte Teams de test `autre-collaborateur`) |

Évaluation de l'agent déployé (33 phrases libres, aucune carte cliquée), puis remise à zéro :

```powershell
azd ai agent invoke onboarding-assistant --protocol invocations '{"task":"agentic_eval","role":"hr"}'
azd ai agent invoke onboarding-assistant --protocol invocations '{"task":"agentic_eval","role":"technician","seed":false}'
pwsh tools/reset-demo.ps1
```

Après chaque `azd deploy`, fermer les sessions restées sur l'ancienne version :

```powershell
pwsh tools/refresh-teams-sessions.ps1
```

## 4. Donner l'accès aux testeurs

Chaque testeur a besoin de deux rôles, qui ne donnent aucun droit d'administration :

| Rôle | Portée |
| --- | --- |
| Foundry User | projet Foundry |
| Foundry Agent Consumer | agent `onboarding-assistant` |

```powershell
$project = az resource show --ids <id-du-projet> --query id -o tsv
az role assignment create --assignee <oid> --role "Foundry User" --scope $project
az role assignment create --assignee <oid> --role "Foundry Agent Consumer" --scope "$project/agents/onboarding-assistant"
```

## 5. Publier dans Teams et Microsoft 365 Copilot

La publication native Foundry crée l'application Teams, la rend disponible dans Microsoft 365 Copilot et
enregistre l'agent dans le registre Agent 365. Un seul agent sert les deux canaux.

Depuis le portail Foundry : agent `onboarding-assistant` > **Publish** > **Teams and Microsoft 365
Copilot**. Ou en ligne de commande :

```powershell
python tools/publish_m365.py --scope Shared --app-version 1.0.0
```

- `Shared` : visible uniquement par la personne qui publie, sans approbation. Utile pour un premier essai.
- `Tenant` : soumis à l'approbation d'un administrateur dans le centre d'administration Microsoft 365
  (**Agents** > **Demandes**). Une fois approuvé, l'agent apparaît dans Teams, dans Copilot et dans le
  registre des agents.

Chaque nouvelle publication demande un `--app-version` supérieur. Une publication n'est nécessaire que si
le nom, la description ou les icônes changent ; un `azd deploy` suffit pour le code.

Pour un test sans approbation d'administrateur, il est aussi possible de charger le paquet généré par
`azd deploy` pour chaque testeur :

```powershell
python tools/package_personal.py appPackage.zip .azure/accueil-teams.zip --copilot --version 1.0.1
```

Puis, dans Teams : **Applications** > **Gérer vos applications** > **Charger une application** >
**Charger une application personnalisée**.

La démonstration est décrite dans [demo.md](demo.md).

## 6. Base documentaire (facultatif)

Sans configuration, l'agent répond à partir de la base locale `knowledge/`. Pour utiliser AI Search :

1. Créer un service AI Search (niveau gratuit suffisant) et donner à l'identité de l'agent le rôle
   **Search Index Data Reader**, et à votre compte **Search Service Contributor** et
   **Search Index Data Contributor**.
2. Indexer :

   ```powershell
   azd env set AZURE_SEARCH_ENDPOINT https://<service>.search.windows.net
   azd env set AZURE_SEARCH_INDEX onboarding-knowledge
   python tools/index_knowledge.py --query "imprimante"
   ```

3. Pour afficher des liens SharePoint dans les citations, copier
   `knowledge/sharepoint-links.example.json` en `knowledge/sharepoint-links.json` et l'adapter.
4. Redéployer (`azd deploy onboarding-assistant`).

Sonde : `{"task":"knowledge_probe","query":"le VPN ne se connecte pas"}`.

## 7. Work IQ, agenda et courrier Microsoft 365

Work IQ (recherche, lecture des agendas) et les serveurs Agenda et Mail d'Agent 365 (invitation, e-mail) sont
appelés avec les droits délégués de l'utilisateur, au travers de toolboxes Foundry. Dans Teams, seules les
connexions OAuth2 fonctionnent : il faut une application Entra.

**Prérequis tenant**, par un administrateur :

- licences Microsoft 365 Copilot et facturation Copilot Credits ;
- consentement administrateur pour les permissions ci-dessous, et rien d'autre (moindre privilège).

| API | Permission déléguée | Pourquoi |
| --- | --- | --- |
| Work IQ | `WorkIQAgent.Ask` | Questions documentaires (`ask`) et lectures (`fetch` : profil, agendas lisibles). Suffit seule : `WorkIQ.Read` refuse `ask`, `WorkIQ.Act` n'ajoute que des écritures. |
| Agent Tools | `McpServers.Calendar.All` | Créneaux communs (`FindMeetingTimes`) et vraie invitation de remise (`CreateEvent`). Seul scope publié pour ce serveur. |
| Agent Tools | `McpServers.Mail.All` | E-mail du Temporary Access Pass au manager (`SendEmailWithAttachments`), brouillon en repli. Seul scope publié pour ce serveur. |
| (jeton) | `offline_access` | Demandé par les connexions OAuth pour renouveler le jeton sans reconnexion. |

Non accordés : `WorkIQ.Read`, `WorkIQ.Act`, `WorkIQAgent.Ask.Selected` (obsolète), `WorkIQSettings.*`.
Chaque toolbox limite en plus les outils exposés (`allowed_tools`) : Work IQ `fetch` et `ask` (aucune
écriture Work IQ) ; Agenda `FindMeetingTimes`, `CreateEvent` et `CancelEvent` (ce dernier pour la sonde
`calendar_probe`, qui annule son propre événement de test) ; Mail `SendEmailWithAttachments` et
`CreateDraftMessage`. La politique Work IQ du tenant reste en lecture seule (« Allow write actions » désactivé) :
elle ne concerne pas les serveurs Agenda et Mail.

**Application Entra** (une seule organisation) :

1. Créer l'application et un secret client.
2. Permissions déléguées : `Work IQ` > `WorkIQAgent.Ask` ; `Agent Tools` > `McpServers.Calendar.All`,
   `McpServers.Mail.All`. Donner le consentement administrateur. Après un retrait de permission, les
   utilisateurs reconsentent la connexion OAuth au premier usage (carte **Autoriser**).

**Connexions et toolboxes Foundry :**

```powershell
$env:WORKIQ_OAUTH_CLIENT_SECRET = "<secret>"
python tools/setup_workiq.py --client-id <app-id>
Remove-Item Env:WORKIQ_OAUTH_CLIENT_SECRET
```

Le script crée six connexions et six toolboxes (Work IQ, Agenda, Mail ; chacune en OAuth et en passthrough
Entra), publie la nouvelle version de chaque toolbox comme version par défaut, renseigne
`WORKIQ_TOOLBOX_ENDPOINT`, `WORKIQ_CALENDAR_ENDPOINT` et `WORKIQ_MAIL_ENDPOINT` dans l'environnement azd (toolbox
OAuth en premier : le passthrough Entra échoue derrière Bot Service) et affiche les URI de redirection à ajouter
à l'application Entra (plateforme **Web**). Ajouter ces URI, puis redéployer l'agent.

Au premier usage, chaque utilisateur donne son consentement depuis la carte **Autoriser** affichée dans
Teams (une fois pour Work IQ, l'agenda et le courrier), puis clique **Réessayer**.

Sondes (au nom de la personne qui invoque, aucune donnée métier) :

- `{"task":"workiq_ask_probe","query":"procédure MFA"}` : noms des documents cités ;
- `{"task":"calendar_probe","attendees":["<adresse>"]}` : crée une vraie invitation le lendemain à 19 h, renvoie
  son `eventId`, puis l'annule (`cancelled: true`, participants prévenus) ;
- `{"task":"mail_probe","to":"<adresse du tenant>"}` : envoie un e-mail de test sans secret, renvoie
  `outcome: sent` et le `messageId`.

Le manager du scénario n'a pas de compte Teams : utiliser une vraie boîte du tenant de démo (par exemple celle
du compte administrateur qui anime la démo) pour montrer la réception de l'e-mail et de l'invitation.

### Mode direct, sans toolbox (`WORKIQ_MODE=direct`)

L'agent appelle lui-même les serveurs MCP Work IQ et Agenda avec le jeton délégué de l'utilisateur ; aucune
toolbox ni connexion Foundry n'est utilisée. C'est le mode à retenir en mode entreprise (les toolboxes Work IQ
ne sont pas prises en charge dans un projet isolé). Le mode toolbox reste le défaut tant que le mode direct
n'est pas validé dans Teams.

Prérequis : le pilote (`MOCK_USER_ALIASES`, profils RH, technicien et nouvel arrivant) et le serveur MCP avec le pont Copilot (étape 9,
`COPILOT_BRIDGE_KEY`) : la page de connexion est hébergée par ce serveur.

1. Reprendre l'application Entra ci-dessus (mêmes permissions déléguées et consentement administrateur).
2. Préparer la configuration :

   ```powershell
   $env:WORKIQ_OAUTH_CLIENT_SECRET = "<secret>"
   python tools/setup_workiq.py --client-id <app-id> --direct          # ajouter --vault en mode entreprise
   Remove-Item Env:WORKIQ_OAUTH_CLIENT_SECRET
   ```

   Le script renseigne `WORKIQ_CLIENT_ID`, `WORKIQ_AUTH_BASE_URL` et le secret, puis affiche l'URI de
   redirection `<serveur MCP>/workiq/callback` à ajouter à l'application Entra (plateforme **Web**). Sans
   `--vault`, il affiche aussi les deux commandes qui donnent l'application et le secret au serveur MCP.
3. Activer le mode et redéployer :

   ```powershell
   azd provision
   azd env set WORKIQ_MODE direct
   azd deploy onboarding-assistant
   ```

   Vérifier avec l'invocation `pilot_status` : `"workiqMode": "direct"` et `"workiqDirect": true`.
4. Dans Teams, ouvrir l'espace technicien ou RH et poser une question (« Où est la procédure MFA ? ») : la
   carte **Autoriser Work IQ** ouvre la page de connexion ; se connecter avec le même compte que dans Teams,
   fermer l'onglet, puis cliquer **Réessayer**. La réunion de remise (« Proposer la réunion de remise », espace RH) et les
   demandes libres (« Trouve un créneau avec <adresse> mardi pour un point d'accueil ») utilisent le même
   jeton ; une proposition d'événement n'est créée qu'après **Envoyer l'invitation** sur la carte.

Retour au mode toolbox : `azd env set WORKIQ_MODE toolbox` puis `azd deploy onboarding-assistant`.
`WORKIQ_FUNCTIONS=0` désactive les fonctions Work IQ du modèle (la recherche directe reste active) ;
`WORKIQ_FUNCTIONS=1` les active aussi en mode toolbox.

## 8. Notifications proactives

La routine `onboarding-sweep-demo`, déclarée dans `azure.yaml`, balaye les dossiers toutes les 5 minutes.
Pour la déclencher sans attendre :

```powershell
azd ai routine dispatch onboarding-sweep-demo
```

Un utilisateur reçoit des notifications après avoir ouvert une première fois la conversation avec l'agent
dans Teams.

## 9. Agent déclaratif Copilot avec tableau interactif (facultatif)

Cette option ajoute dans Microsoft 365 Copilot un agent déclaratif qui affiche un tableau interactif
(MCP app). Il s'appuie sur un serveur MCP hébergé dans Azure Container Apps, qui appelle l'agent hébergé
par l'invocation `copilot_bridge` (identité managée et signature HMAC).

1. **Application Entra de l'API MCP** : exposer une API (`api://<app-id>`) avec la portée déléguée
   `Tickets.Self`.
2. **Image et Container App :**

   ```powershell
   $acr = azd env get-value AZURE_CONTAINER_REGISTRY_NAME
   az acr build -r $acr -t onboarding-mcp:1 -f mcp-server/Dockerfile .
   az containerapp create -g <groupe> -n onboarding-mcp --environment <environnement-aca> `
     --image "$acr.azurecr.io/onboarding-mcp:1" --registry-server "$acr.azurecr.io" --registry-identity system `
     --system-assigned --ingress external --target-port 8000 --min-replicas 1 --max-replicas 1 `
     --secrets bridge-key=<COPILOT_BRIDGE_KEY> `
     --env-vars TENANT_ID=<tenant-id> API_CLIENT_ID=<app-id-api-mcp> MCP_USER_ALIASES="<alias>" `
       RESOURCE_SERVER_URL=https://<fqdn>/mcp AGENT_INVOCATIONS_URL=<point-d-invocation-de-l-agent> `
       COPILOT_BRIDGE_KEY=secretref:bridge-key
   ```

   `AGENT_INVOCATIONS_URL` est la valeur `AGENT_ONBOARDING_ASSISTANT_INVOCATIONS_ENDPOINT` de
   l'environnement azd. Pour que le widget puisse appeler le serveur, ajouter ensuite
   `CORS_ORIGINS=https://<empreinte>.widget-renderer.usercontent.microsoft.com`, où `<empreinte>` est le
   SHA-256 hexadécimal du nom d'hôte du serveur MCP. Donner à l'identité managée de la Container App les rôles **Foundry User** (projet)
   et **Foundry Agent Consumer** (agent).
3. **Application Entra cliente de Copilot** : URI de redirection
   `https://teams.microsoft.com/api/platform/v1.0/oAuthRedirect`, permission déléguée `Tickets.Self` avec
   consentement administrateur, secret client.
4. **Inscription OAuth et paquet :**

   ```powershell
   azd env set MCP_SERVER_URL https://<fqdn>/mcp
   azd env set MCP_API_CLIENT_ID <app-id-api-mcp>
   azd env set COPILOT_APP_ID (New-Guid)
   azd env set COPILOT_OAUTH_CLIENT_ID <app-id-client>
   azd env set COPILOT_OAUTH_CLIENT_SECRET <secret>
   azd env set COPILOT_SHAREPOINT_SITE https://<tenant>.sharepoint.com/sites/<site>
   python tools/register_copilot_oauth.py .azure/accueil-copilot-agent.zip
   ```

   Le script se connecte au Teams Developer Portal par code d'appareil (compte administrateur), enregistre
   la configuration OAuth et construit le paquet.
5. Charger `.azure/accueil-copilot-agent.zip` dans Teams (**Gérer vos applications** > **Charger une
   application**) ou le publier pour un groupe depuis le centre d'administration.

## 9 bis. Passerelle ITSM : le ticketing dans le microservice MCP (ADR-006)

Le bouchon de ticketing quitte l'agent : le serveur MCP de l'étape 9 devient la passerelle unique vers l'ITSM,
avec un état persistant. L'agent l'appelle avec le jeton de son identité d'agent et l'identité de l'utilisateur
dans un en-tête signé.

1. **Stockage** (le module `infra/modules/mcp-server.bicep` le crée avec `itsmStorageAccountName`) : compte
   Blob avec clé partagée désactivée, conteneur `itsm-mock`, rôle **Storage Blob Data Contributor** sur le
   conteneur pour l'identité managée de la Container App. La stratégie de l'abonnement de démo coupe l'accès
   public des comptes de stockage : rattacher le compte à un périmètre de sécurité réseau (règle entrante :
   identités managées de l'abonnement) et régler `publicNetworkAccess` sur `SecuredByPerimeter`. Mode
   isolé : endpoint privé et `Disabled`.

   ```powershell
   az network perimeter create -n nsp-<env> -g <groupe> -l <région>
   az network perimeter profile create -n itsm --perimeter-name nsp-<env> -g <groupe>
   az network perimeter profile access-rule create -n allow-subscription-mi --profile-name itsm `
     --perimeter-name nsp-<env> -g <groupe> --subscriptions "[0].id=/subscriptions/<abonnement>"
   az network perimeter association create -n st-itsm --perimeter-name nsp-<env> -g <groupe> `
     --access-mode Enforced --private-link-resource "{id:<id-du-compte>}" --profile "{id:<id-du-profil>}"
   az storage account update -n <compte> -g <groupe> --public-network-access SecuredByPerimeter
   ```

2. **Serveur MCP** : nouvelle image, puis variables (mêmes alias que l'agent) :

   ```powershell
   az acr build -r $acr -t onboarding-mcp:<version> -f mcp-server/Dockerfile .
   az containerapp update -g <groupe> -n onboarding-mcp --image "$acr.azurecr.io/onboarding-mcp:<version>" `
     --set-env-vars ITSM_BACKEND=blob ITSM_STORAGE_BLOB_ENDPOINT=https://<compte>.blob.core.windows.net `
       ITSM_STORAGE_CONTAINER=itsm-mock MCP_USER_ALIASES="<valeur de MOCK_USER_ALIASES>" `
       AGENT_APP_IDS=<AGENT_ONBOARDING_ASSISTANT_INSTANCE_IDENTITY_CLIENT_ID> `
       AGENT_OBJECT_IDS=<AGENT_ONBOARDING_ASSISTANT_INSTANCE_IDENTITY_PRINCIPAL_ID>
   ```

   `/healthz` doit répondre `{"mode":"itsm-gateway","persistent":true}`. Une seule réplique (anti-rejeu en
   mémoire).
3. **Agent** :

   ```powershell
   azd env set ITSM_MODE mcp
   azd env set ITSM_MCP_URL https://<fqdn>/mcp
   azd env set ITSM_MCP_SCOPE api://<app-id-api-mcp>/.default
   azd deploy onboarding-assistant
   pwsh tools/refresh-teams-sessions.ps1
   ```

4. **Vérifier** : `pilot_status` indique `"itsmMode": "mcp"` ; la sonde `itsm_e2e` déroule RH → technicien →
   nouvel arrivant sur la passerelle (déclaration, étape cochée, vue du nouvel arrivant sans note interne,
   demande idempotente, refus attendus) et remet la démo à zéro :

   ```powershell
   azd ai agent invoke onboarding-assistant --protocol invocations '{"task":"itsm_e2e"}'
   ```

   `"reset": false` conserve l'état produit. Dans Application Insights, les dépendances de l'agent vers l'hôte
   du serveur MCP apparaissent (`dependencies | where target startswith "onboarding-mcp"`).

Repli : `azd env set ITSM_MODE embedded` (avec `EMBEDDED_MOCK_API=1`), `azd deploy`, puis
`tools/refresh-teams-sessions.ps1`. Les tableaux Copilot suivent la passerelle tant que `ITSM_BACKEND` est
défini sur le serveur MCP ; le retirer rétablit le relais vers l'agent.

Le widget peut être prévisualisé sans tenant : `python -m http.server` à la racine du dépôt, puis
`http://localhost:8000/tools/widget-preview.html?profil=hr` (ou `support`, `collaborator`).

## Déploiement en mode entreprise

Procédure **déployée et testée de bout en bout** (décembre 2026) dans un environnement azd séparé, raccordé à un hub
simulé (`infra/test-hub/`, pare-feu Basic, zones DNS centrales, faux site ITSM). Détails et paramètres dans
[infra/README.md](../infra/README.md), flux et résultats dans [securite/connectivite.md](securite/connectivite.md).
Les étapes 1 à 5 restent valables ; ci-dessous, ce qui change.

1. **Choisir le mode avant le premier `azd provision`** : l'injection VNet ne peut pas être ajoutée à un compte
   Foundry existant. Utiliser un nouvel environnement azd (`azd env new <nom>`).
2. **Réseau du client** :

   ```powershell
   azd env set ENABLE_NETWORK_ISOLATION true
   azd env set DEPLOY_APIM false
   azd env set HUB_VNET_RESOURCE_ID <id-du-vnet-hub>
   azd env set HUB_FIREWALL_PRIVATE_IP <ip-privée-du-pare-feu>
   azd env set PRIVATE_DNS_ZONES_MODE existing        # create | existing | policy
   azd env set PRIVATE_DNS_ZONES_RESOURCE_GROUP_ID <id-du-groupe-des-zones>
   ```

   Zones centrales attendues : `privatelink.cognitiveservices.azure.com`, `privatelink.openai.azure.com`,
   `privatelink.services.ai.azure.com`, `privatelink.azurecr.io`, `privatelink.vaultcore.azure.net`,
   `privatelink.blob.core.windows.net` (et `privatelink.search.windows.net` avec AI Search), liées au spoke.
3. **Serveur MCP interne et passerelle ITSM** :

   ```powershell
   azd env set DEPLOY_MCP_SERVER true
   azd env set MCP_INTERNAL_ONLY true          # environnement Container Apps interne, IP privée de snet-aca
   azd env set ITSM_GATEWAY true               # compte Blob de l'état, endpoint privé
   azd env set MCP_API_CLIENT_ID <app-id-api-mcp>
   azd env set COPILOT_BRIDGE_KEY_IN_VAULT true
   azd env set COPILOT_BRIDGE_KEY <64 hex>     # vidé après le premier provisionnement
   ```

4. **Fenêtre de déploiement** (seulement si le poste n'est pas dans le réseau) :
   `azd env set DEPLOYMENT_ALLOWED_IP <ip-publique-du-poste>` ; le compte Foundry admet cette seule IP en plus de
   ses endpoints privés. L'ACR et le Key Vault restent privés.
5. **Provisionner**, puis faire poser par l'équipe réseau l'appairage retour, les liens des zones DNS centrales vers
   le spoke et les règles de pare-feu listées dans [securite/connectivite.md](securite/connectivite.md) :
   `azd provision`.
6. **Construire et déployer** — `azd deploy` ne fonctionne pas avec l'ACR privé (construction distante refusée) ;
   utiliser la tâche ACR à identité système :

   ```powershell
   azd env set COPILOT_BRIDGE_KEY ""
   pwsh tools/deploy-agent-entreprise.ps1 -Mcp      # images agent + MCP, version de l'agent par l'API
   azd env set MCP_SERVER_IMAGE <acr>.azurecr.io/onboarding-mcp:<tag>
   azd env set MCP_AGENT_INVOCATIONS_URL (azd env get-value AGENT_ONBOARDING_ASSISTANT_INVOCATIONS_ENDPOINT)
   azd env set ITSM_MODE mcp
   azd env set ITSM_MCP_URL (azd env get-value MCP_SERVER_URL)
   azd env set ITSM_MCP_SCOPE api://<app-id-api-mcp>/.default
   azd provision                                     # rôles de l'identité d'agent, MCP, endpoint privé blob
   pwsh tools/deploy-agent-entreprise.ps1 -SkipBuild # nouvelle version avec les variables ITSM
   ```

7. **Work IQ direct** : `WORKIQ_MODE=direct`, `WORKIQ_CLIENT_ID`, `WORKIQ_CLIENT_SECRET_IN_VAULT=true` et le
   secret le temps d'un `azd provision` (puis `azd env set WORKIQ_CLIENT_SECRET ""` et
   `tools/deploy-agent-entreprise.ps1 -SkipBuild`). URI de redirection `<serveur MCP>/workiq/callback` ; avec un
   serveur MCP interne, la page n'est joignable que depuis le réseau (VPN) ou par l'entrée HTTPS du client.
8. **Tester** : `pwsh tools/test-reseau-entreprise.ps1` (sonde dans le sous-réseau du serveur MCP, journaux du
   pare-feu, Application Insights ; preuves dans `%TEMP%`). Avec le hub de test : `-UpdateHub` une fois après le
   provisionnement du spoke.
9. **Teams** : `pwsh tools/deploy-agent-entreprise.ps1 -SkipBuild -SkipVersion -PublishPackage appPackage.zip`
   active l'exception Activity (`enable_m365_public_endpoint`) et télécharge le paquet ; publier par
   `POST {projet}/agents/<nom>/microsoft365/publish` (voir securite/connectivite.md).
10. **Refermer la fenêtre** : `azd env set DEPLOYMENT_ALLOWED_IP ""` puis `azd provision`
    (`publicNetworkAccess=Disabled`).
## 10. Nettoyer

```powershell
azd down --purge
```

Supprimer aussi, s'ils ont été créés à la main : la Container App du serveur MCP, le service AI Search, les
applications Entra et la publication dans le centre d'administration Microsoft 365.

## Dépannage

| Symptôme | Piste |
| --- | --- |
| « Je ne peux pas vous identifier » | OID absent de `MOCK_USER_ALIASES`, ou `EXPECTED_TENANT_ID` différent du tenant du compte. |
| Ancien comportement après un déploiement | Lancer `tools/refresh-teams-sessions.ps1`. |
| Carte **Autoriser** qui revient | URI de redirection de la connexion absente de l'application Entra Work IQ. |
| Mode direct : « Lien expiré » ou « Compte différent » | Lien de plus de 10 minutes ou déjà utilisé, ou connexion avec un autre compte que celui de Teams : relancer la demande dans Teams. |
| Mode direct : `workiqDirect` à `false` | `COPILOT_BRIDGE_KEY`, `WORKIQ_CLIENT_ID`, secret ou `WORKIQ_AUTH_BASE_URL` manquant (journal `workiq_direct_disabled`). |
| 403 à l'appel de l'agent | Rôle Foundry Agent Consumer manquant sur l'agent. |
| `itsm_e2e` : écritures en 503 | Stockage ITSM inaccessible au serveur MCP : rôle Blob, périmètre réseau ou `publicNetworkAccess` (journal `httpx` 403 du serveur MCP). |
| Agent → MCP en 401 | `AGENT_APP_IDS` ne contient pas l'identité d'agent (journal `Jeton applicatif refusé : appid ...`), ou `ITSM_MCP_SCOPE` erroné. |
| Logs | Application Insights du projet, ou `azd ai agent monitor onboarding-assistant`. |
