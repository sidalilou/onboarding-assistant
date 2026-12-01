# ADR-001 : Foundry hosted agent en protocole Activity natif

- **Statut** : accepté (POC)
- **Contexte** : l'assistant doit vivre dans Teams / M365 Copilot, streamer ses réponses, afficher des
  cartes de confirmation, réagir à l'installation et envoyer un accueil proactif.

## Décision

- Hébergement : **Foundry hosted agent** en Python (`azure-ai-agentserver-activity`, `ActivityAgentServerHost`).
- Handlers **M365 Agents SDK** : `on_message` (streaming via helpers : statut, morceaux, final ; 1:1),
  `on_card_action` (confirmation avant écriture), installation (stockage de la référence de conversation).
- Orchestration et outils : **Microsoft Agent Framework** ; modèle appelé via Responses API.
- Publication Foundry → Teams / M365 Copilot (Bot Service, app Entra et manifeste gérés par Foundry) :
  - portée **Shared** (BotServiceRbac) pour le développement : pas d'approbation admin, seuls les
    utilisateurs ayant des droits Foundry y accèdent ;
  - portée **Tenant** (BotServiceTenant) pour les testeurs : approbation admin, puis stratégies
    d'autorisation et de configuration (préinstallation) ciblant un groupe de testeurs.
- Protocoles exposés : **activity** (Teams) et **`/invocations`** (déclenchement par une Routine pour l'accueil proactif).
- Surface principale : **Teams en conversation 1:1** (seule surface où le streaming est disponible) ;
  M365 Copilot en surface secondaire (streaming, cartes et proactif à vérifier).
- En mode isolé (VNet), `enable_m365_public_endpoint` n'ouvre que la route Activity, filtrée par IP
  (voir ADR-005 pour l'ordre des décisions réseau).

## Alternatives écartées

- **Responses + traduction de canal** : pas de streaming, pas d'actions de carte ni d'événements.
- **DIY Container Apps + Bot Service** : mêmes handlers, mais hébergement, identité, état et traces à
  construire soi-même. Conservé comme **repli** (voir ADR-002).

## Conséquences

- (+) Hébergement géré, identité d'agent Entra, `FoundryStorage`, traces/évaluations/versions, Routines, contrôles VNet.
- (−) Pas de contrôle du Bot Service (pas de connexion OAuth/SSO personnalisée), endpoint Teams public
  filtré par IP, pas de citations natives en Activity, SDK .NET encore en préversion.
- (−) Pas de SSO ni de passthrough du jeton utilisateur : l'identité utilisateur est transmise selon ADR-002.
- Streaming Teams : 1 requête/s, texte cumulé à chaque morceau, cartes uniquement dans le message final,
  délai maximal 10 min.
