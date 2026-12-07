# ADR-007 : Orchestration agentique RH ↔ technicien (Harness Agent, Agent Skills, approbations)

- **Statut** : accepté (POC, décembre 2026). Repli : `ORCHESTRATION_MODE=legacy`.
- **Contexte lié** : ADR-001 (agent hébergé, Agent Framework), ADR-002 (identité), ADR-006 (passerelle ITSM MCP).

## Contexte

Les espaces RH et technicien étaient des machines à états à base de mots-clés et de boutons : le modèle
n'intervenait que pour extraire une déclaration d'arrivée et pour les questions Work IQ libres. Le parcours était
figé sur une seule arrivante fictive, la navigation passait par des cartes, et l'arrivant (sans poste pendant
l'onboarding) recevait des messages qu'il ne pouvait pas lire. Le besoin : une conversation fluide en langage
naturel, dans Teams et Microsoft 365 Copilot, sur plusieurs arrivées en parallèle, avec un agent qui raisonne et
enchaîne plusieurs outils, sans relâcher les garde-fous.

## Décision

1. **Un agent par profil, construit avec le Harness Agent** de Microsoft Agent Framework (`create_harness_agent`,
   `agent-framework-core` 1.26, version stable la plus récente sur PyPI) : instructions, outils et skills propres
   au rôle (RH ou technicien), boucle d'outils bornée (10 itérations), compaction du contexte, télémétrie.
   Désactivés : mémoire fichier (conteneur partagé), recherche web (sources non validées), todo et mode (inutiles
   en conversation), auto-approbation des outils. Un tour = une session neuve ; l'historique court (8 échanges,
   12 h) est rejoué depuis le stockage de l'hôte.
2. **Agent Skills** (`SkillsProvider`, fichiers `SKILL.md` du dépôt, chargés à la demande par `load_skill`) :
   `regles-rh`, `transmission-identifiants`, `preparation-poste` (RH) ; `procedures-technicien`,
   `preparation-poste`, `qualification-demande` (technicien). Source de confiance : lecture sans approbation,
   aucun script exécutable.
3. **Outils filtrés par rôle, liés à l'identité vérifiée** (`src/agent/agentic/tools.py`) : l'identité vient de
   l'activité Teams vérifiée, jamais du modèle. Défense en profondeur : seuls les outils du rôle sont enregistrés,
   et un middleware de fonction refuse tout autre nom. Les RH n'ont aucun outil de validation d'étape ; les notes
   internes ne sont lisibles que par le technicien.
4. **Toute écriture passe par une approbation** : les outils d'écriture sont déclarés
   `approval_mode="always_require"`. Le modèle ne peut qu'émettre une `function_approval_request` ; l'hôte la
   transforme en carte de confirmation (aperçu revalidé, jeton à usage unique, 15 minutes) et seul le clic de la
   personne exécute l'écriture, avec une clé d'idempotence dérivée du jeton (un double clic n'écrit pas deux fois).
   La réponse d'approbation n'est pas renvoyée au modèle : l'exécution est déterministe et vérifiée par le code.
5. **Secret** : la création de compte est simulée (identifiant `prenom.nom@<domaine fictif>`, groupes, licences) ;
   pas de mot de passe mais un Temporary Access Pass simulé, généré au moment de l'envoi approuvé, transmis dans le
   seul e-mail Work IQ (envoi, sinon brouillon Outlook, sinon remise en présentiel) puis oublié. Il n'apparaît ni
   dans la conversation, ni dans une carte, ni dans le dossier, ni dans les journaux (vérifié par les tests).
6. **ITSM** : le transport JSON-RPC maison vers la passerelle MCP est conservé derrière les outils. L'outil MCP natif
   d'Agent Framework (`MCPStreamableHTTPTool`) exposerait les outils `itsm_*` bruts au modèle (arguments libres,
   `support=true`) et ne sait pas signer chaque corps de requête (en-tête utilisateur HMAC avec empreinte du
   corps, ADR-006) ; il exige en outre `mcp>=2.2`, incompatible avec le SDK du serveur MCP. Le transport gagne une
   reprise bornée (lectures : 3 essais ; écritures : seulement si la requête n'a pas pu partir) et un client HTTP
   réutilisé.
7. **Périmètre de la démo** : RH et technicien pendant l'onboarding ; le jour J, l'arrivant devient un 3e rôle
   agentique (`newcomer`, skill `support-arrivant`) incarné par le compte Teams de test, rattaché à la première
   arrivée dont le compte est créé (désactivable par `NEWCOMER_DAY_ONE=0`). L'espace historique complet reste derrière
   `NEWCOMER_SPACE=1` (désactivé par défaut).

## Conséquences

- Les cartes ne servent plus qu'au démarrage (prompts cliquables) et aux confirmations ; les réponses sont en
  Markdown riche (tableaux, frises en texte), lisibles dans Teams et Copilot.
- Évaluation reproductible : 33 scénarios en phrases libres (invocation `agentic_eval`, ou
  `tools/agentic_eval.py` en local) mesurent les outils appelés, les approbations attendues, les refus par rôle,
  l'absence de secret et l'absence d'écriture sans approbation.
- Latence : 4 à 12 s par tour selon le nombre d'outils (indicateur de saisie toutes les 4 s, délai maximal 75 s).
- Les anciens parcours restent disponibles en `legacy` et couverts par leurs tests.
