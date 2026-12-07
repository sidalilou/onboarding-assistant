# Assistant d'accueil des nouveaux arrivants (POC)

Assistant Microsoft Teams et Microsoft 365 Copilot qui accompagne l'arrivée d'un collaborateur, de la
déclaration par les RH jusqu'à la remise de son poste, et qui prend en charge ses premières demandes de
support. Il est construit sur un **agent hébergé Microsoft Foundry** (Python, protocole Activity natif) et
s'appuie sur **Work IQ** pour l'agenda et la recherche Microsoft 365.

> [!IMPORTANT]
> Preuve de concept. Toutes les données sont fictives : le ticketing est simulé par un bouchon, servi par le
> microservice MCP (passerelle ITSM), qui reproduit le contrat d'API cible. Aucune action réelle n'est faite sur les comptes, droits, MFA,
> logiciels ou équipements.

## Fonctionnalités

| Profil | Dans Teams / Copilot |
| --- | --- |
| **RH** | En langage naturel (Teams ou Copilot), sur toutes ses arrivées : déclare une ou plusieurs arrivées (une carte de confirmation pour le lot), suit le portefeuille et les retards, simule la création du compte et fait envoyer le Temporary Access Pass au manager par e-mail (Work IQ ; affiché une seule fois à la RH, jamais conservé), organise la réunion de remise avec le technicien, enregistre l'accord de l'arrivant, relance le support, prépare le pack d'accueil. Ne valide aucune étape technique. |
| **Technicien** | File des préparations de toutes les arrivées triée par échéance, poste déduit du service avec contrôle du stock, procédures (Agent Skills), validation des étapes avec contrôles obligatoires, retards signalés aux RH, file support. |
| **Nouvel arrivant** | Sans poste pendant l'onboarding : n'utilise pas l'assistant. Le jour J, il est accueilli dans Teams : son dossier, réponses depuis la documentation validée avec la source, problème transformé en demande au support pré-remplie (`NEWCOMER_DAY_ONE`, mode agentique). |

Orchestration : un agent Harness de Microsoft Agent Framework par profil, avec outils filtrés par rôle, Agent Skills
et approbation de toute écriture sur carte ([ADR-007](docs/decisions/ADR-007-orchestration-agentique.md)).

Fonctions transverses :

- **Notifications Teams** croisées (arrivée déclarée, compte créé, étape validée, retard, relance, créneau
  proposé puis accepté, nouvelle demande) et routine Foundry qui simule l'automatisation du compte à J-7 et
  détecte les échéances dépassées.
- **Recherche Work IQ** (SharePoint, OneDrive, Outlook, Teams) pour les RH et les techniciens, avec les
  droits délégués de la personne.
- **Un seul agent** publié nativement par Foundry dans Teams et Microsoft 365 Copilot, enregistré dans le
  registre Agent 365.
- En option, un **agent déclaratif Copilot** avec un tableau interactif (MCP app) branché sur les mêmes
  données.

## Architecture

![Architecture du POC](docs/architecture/architecture-poc-epure.png)

| Composant | Rôle |
| --- | --- |
| Agent hébergé Foundry (`src/agent`) | Traite les activités Teams et Copilot, orchestre le modèle (Microsoft Agent Framework), applique les rôles. |
| Microservice MCP, passerelle ITSM (`mcp-server`) | Seul accès au ticketing pour Teams (agent : jeton de l'identité d'agent et utilisateur signé) et Copilot (OAuth délégué) ; rôles, filtrage des notes internes, journalisation ; état persistant dans Blob Storage. Prévient l'agent par le pont signé pour les notifications Teams. Voir [ADR-006](docs/decisions/ADR-006-mcp-passerelle-itsm.md). |
| Bouchon de ticketing (`mock-api`) | API fictive fidèle au contrat cible, servie par la passerelle ITSM ; repli possible dans le conteneur de l'agent (`ITSM_MODE=embedded`). |
| Routine Foundry | Balaye les dossiers toutes les 5 minutes et déclenche les notifications. |
| Foundry IQ / AI Search (`knowledge`) | Base documentaire « Support IT » citée dans les réponses. |
| Work IQ (toolboxes Foundry ou mode direct) | Agenda (créneaux communs, invitation) et recherche Microsoft 365 en droits délégués ; en mode direct, appel depuis le code de l'agent et fonctions exposées au modèle dans les espaces RH et technicien. |

Détails : [docs/architecture.md](docs/architecture.md) et décisions dans [docs/decisions](docs/decisions).

**Mode entreprise.** Le même gabarit se déploie dans une landing zone existante : réseau spoke appairé au
hub, sortie par le pare-feu du hub, Foundry sans accès public avec l'Agent Host injecté dans un
sous-réseau délégué, endpoints privés (AI Search, Container Registry, Key Vault), microservice MCP dans
le VNet devant l'outil ITSM (APIM interne en alternative) et diagnostics vers Log Analytics. Voir
[le schéma](docs/architecture/architecture-entreprise.png), [infra/README.md](infra/README.md) et
[docs/securite/connectivite.md](docs/securite/connectivite.md).

## Démarrage rapide (local, sans Azure)

Prérequis : Python 3.12.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev,hosted,workiq]" -r mcp-server/requirements.txt
python -m pytest -q
```

La répétition du parcours complet en console, sans Teams ni Azure :

```powershell
python -m pytest -s -q tests/test_parcours_trois_profils.py
```

Voir [docs/developpement-local.md](docs/developpement-local.md) pour lancer le bouchon et l'agent en local.

## Déploiement

Le guide pas à pas, prérequis compris, est dans [docs/deploiement.md](docs/deploiement.md) :

1. Provisionner Foundry et déployer l'agent (`azd provision`, `azd deploy`).
2. Configurer les profils du pilote et les rôles des testeurs.
3. Brancher la base documentaire et Work IQ.
4. Publier dans Teams et Microsoft 365 Copilot, puis l'enregistrer dans Agent 365.
5. Déployer le serveur MCP (passerelle ITSM) et, en option, l'agent déclaratif Copilot.

Le scénario de démonstration RH ↔ technicien est décrit dans [docs/demo.md](docs/demo.md).

## Structure du dépôt

| Dossier | Contenu |
| --- | --- |
| `src/agent` | Agent hébergé : hôte Activity, espaces RH et technicien, outils collaborateur, Work IQ |
| `mock-api` | Bouchon de l'API de ticketing (FastAPI) |
| `mcp-server` | Microservice MCP : passerelle ITSM (outils `itsm_*` de l'agent) et agent déclaratif Copilot (widget `tableau.html`) |
| `m365` | Cartes adaptatives, manifeste Teams, paquet de l'agent déclaratif |
| `knowledge` | Pages fictives de la base « Support IT » |
| `infra` | Bicep (Foundry, modèle, registre, supervision ; réseau privé et APIM en option) |
| `specs` | Contrat d'API anonymisé et sous-ensemble exposé à l'agent |
| `tools` | Scripts de déploiement, d'indexation, de paquetage et de démonstration |
| `docs` | Besoin, architecture, déploiement, démonstration, sécurité, décisions |

## Sécurité

- L'identité vient toujours de l'activité Teams vérifiée par Foundry (tenant et `aadObjectId`), jamais d'un
  texte saisi ou d'une sortie du modèle. Le profil nouvel arrivant ne reçoit jamais de droit technicien.
- Toute écriture passe par une carte de confirmation et une clé d'idempotence.
- Work IQ et Microsoft Graph sont appelés avec les droits délégués de l'utilisateur, jamais avec une
  identité applicative.
- Aucun secret dans le dépôt : les valeurs propres à un environnement sont dans l'environnement azd
  (`.azure/`, ignoré par git). Voir [.env.example](.env.example).
- Le garde-fou `tools/anonymization_guard.py` (crochet `.githooks/pre-commit` et CI) bloque l'ajout de
  données nominatives ou propres au tenant.

Analyse de menaces : [docs/securite/menaces.md](docs/securite/menaces.md). Pour signaler une
vulnérabilité, voir [SECURITY.md](SECURITY.md).

## Limites connues

- Le ticketing est un bouchon : l'adaptateur de l'outil ITSM cible reste à écrire dans le microservice MCP
  (authentification par compte de service ou OAuth Entra, sortie HTTPS par le hub ; voir
  [ADR-006](docs/decisions/ADR-006-mcp-passerelle-itsm.md)).
- Work IQ et l'agent déclaratif nécessitent des licences Microsoft 365 Copilot ; les notifications push
  restent dans Teams.
- La clé du pont Copilot est une variable d'environnement de l'agent : en production, la placer dans
  Key Vault.

## Contribuer

Voir [CONTRIBUTING.md](CONTRIBUTING.md). Ce projet applique le
[Microsoft Open Source Code of Conduct](https://opensource.microsoft.com/codeofconduct/).

## Licence

[MIT](LICENSE).

## Marques

Ce projet peut contenir des marques ou logos de projets, produits ou services. L'utilisation autorisée des
marques ou logos Microsoft est soumise aux
[Microsoft's Trademark & Brand Guidelines](https://www.microsoft.com/legal/intellectualproperty/trademarks/usage/general).
L'utilisation de marques ou logos Microsoft dans des versions modifiées de ce projet ne doit pas prêter à
confusion ni laisser entendre un parrainage de Microsoft. L'utilisation de marques ou logos tiers est soumise
aux politiques de ces tiers.
