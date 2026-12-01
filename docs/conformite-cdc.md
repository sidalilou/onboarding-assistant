# Conformité au cahier des charges du POC (v0.1)

Chaque critère est relié aux tests ou preuves qui le couvrent. Légende : ✅ couvert et testé · 🟡 démontré sur le pilote, cible à valider · ⏳ dépend du Client.

## Parcours prioritaire

| Exigence | État | Mise en œuvre | Preuves |
| --- | --- | --- | --- |
| Préparer une arrivée (nom de test, date, service, lieu, compte pilote ; compte, matériel, logiciels, charte, remise) | ✅ | Bureau technicien : `dossier` → **Déclarer cette arrivée**, puis une carte par étape (procédure, 4 contrôles, preuve attendue, point d'attention). Plusieurs arrivants gérés ; la démo n'utilise que Camille. Simulation d'installation logicielle (journal type stdio affiché dans Teams, aucune écriture). | `test_technician_pilot.py` (contrôles obligatoires, simulation d'installation, cartes expirées/empruntées refusées) |
| Déclaration par les RH et suivi de l'arrivée (retour de l'atelier de cadrage) | 🟡 | Espace RH : déclaration en langage naturel avec aperçu, frise d'avancement avec échéances (compte J-7 … remise J0), alerte en cas de retard signalé par le support ou d'échéance dépassée, relance tracée du support, rendez-vous d'accueil via Work IQ. Le technicien est prévenu de chaque déclaration, relance et nouvelle demande. Le nouvel arrivant n'est notifié qu'une fois son compte créé. Rôle `rh` du bouchon : extension proposée du contrat, à aligner sur le portail RH du Client. | `test_hr_pilot.py` (droits RH sans droit technicien, notifications au bon moment, retard puis relance, alerte unique par échéance, routage Teams) |
| Accueillir dans Teams sans doublon | 🟡 | Accueil à l'installation de l'application (référence de conversation conservée) ; routine Foundry `onboarding-sweep-demo` (toutes les 5 min) qui notifie uniquement les changements non encore notifiés. Déclencheur cible (événement « arrivée déclarée ») à valider par le Client. | `test_installation_stores_reference_and_welcomes_once`, `test_autopilot.py` |
| Guider : progression réelle et prochaine étape | ✅ | Lecture en direct de l'API (`done/total`, prochaine étape) dans **Mon premier jour**. | `test_premier_jalon.py`, `test_day_one.py` |
| Répondre à partir de documents validés en citant la source ; signaler l'absence de source | ✅ | Base « Support IT » (12 pages : VPN, MFA, impression, messagerie, postes d'exploitation, phishing, télétravail…) indexée dans AI Search (46 passages, analyseur français). Citation « Titre — Section (fichier) ». Les résultats sans terme commun avec la question sont écartés : aucune source n'est inventée. Repli sur la base locale validée si la recherche est indisponible. | `test_alignement_cdc.py` (citation, hors sujet, panne, sonde), `knowledge_probe` en déploiement |
| Qualifier une demande (besoin, symptôme, impact, essais) et présenter catégorie, titre, description avant création | ✅ | Brouillon structuré ; catégorie résolue sur le catalogue ; carte de confirmation. | `test_draft_with_free_category_and_qualification_is_created_after_confirmation`, `test_scenario_3_*` |
| Toute modification du brouillon impose une nouvelle confirmation | ✅ | La clé d'idempotence dépend de la version du brouillon ; elle est figée après la première tentative. | `test_modified_draft_changes_the_key_before_any_attempt_and_is_frozen_after`, `test_modified_confirmation_creates_once_and_replay_returns_same_reference` |
| Référence affichée uniquement après succès de l'API ; reprise = même référence | ✅ | Clé de création stable ; un échec ou une réponse perdue n'est jamais annoncé comme une création. | `test_idempotency_key_survives_a_lost_response`, `test_double_confirmation_creates_a_single_ticket`, `test_uncertain_write_never_confirms_*` |
| Suivi : statut et précisions publiques | ✅ | Détail du ticket et commentaire public après confirmation. | `test_scenario_5_public_comment_requires_confirmation` |
| Notes internes invisibles du collaborateur | ✅ | Filtrage côté API **et** côté client de l'agent ; le MCP ne les expose pas. | `test_internal_content_hidden_from_collaborator`, `test_ticket_detail_is_sanitized_*`, `test_detail_shows_progress_but_never_internal_notes` |
| Demande hors périmètre ne révèle aucune donnée | ✅ | Le ticket d'un autre utilisateur n'est pas divulgué. | `test_other_user_ticket_is_not_disclosed`, `test_other_users_ticket_is_invisible` |
| Remise du PC : créneau proposé jamais présenté comme confirmé | ✅ | Le créneau reste « proposé » ; l'ajout à l'agenda personnel passe par un brouillon Outlook enregistré par l'utilisateur. | `test_cards.py`, `test_calendar_flow.py` |
| Aucune modification de comptes, droits, MFA, logiciels, équipements | ✅ | Hors périmètre refusé sans appel ; les gestes technicien sont des attestations dans le ticketing fictif. | `test_scenario_6_out_of_scope_request_is_refused_without_any_call`, `test_software_install_simulation_shows_log_without_any_write` |

## Exigences de connexion

| Exigence | État | Mise en œuvre | Reste à faire |
| --- | --- | --- | --- |
| Identité et droits : service appelant + personne Teams ; l'agent ne choisit pas son identité | 🟡 | Hosted agent : identité authentifiée par Foundry rapprochée de l'activité Teams (tenant + `aadObjectId`), sinon refus. MCP sur ACA : identité tirée de l'`oid` du jeton délégué (OAuth passthrough), jamais d'un paramètre. | Rapprochement Entra ↔ compte du ticketing réel ; API cible acceptant un jeton Entra ou passerelle (ADR-002, ADR-004). |
| L'agent collaborateur ne reçoit pas les droits technicien | ✅ | Les opérations support sont absentes du contrat de l'agent et du MCP. | — |
| Réseau : HTTPS, DNS, trajet aller-retour, règles du hub | ⏳ | Démontré sur ACA (HTTPS public, pilote fictif). | Exposition HTTPS de l'API sur site, test de bout en bout depuis Azure (`docs/securite/connectivite.md`, ADR-005). |
| Confirmation liée à la personne et à la version du brouillon ; clé stable | ✅ | Voir parcours. Un brouillon d'un autre utilisateur ou expiré est refusé. | — |
| Erreur d'outil annoncée honnêtement | ✅ | Les échecs sont présentés comme tels, sans référence. | — |
| Traçabilité sans secrets ; sources autorisées | 🟡 | Journaux Application Insights, sondes `pilot_status` et `knowledge_probe`, aucun jeton journalisé. | Rétention, données et liste des documents SharePoint autorisés à définir par le Client. |

## Points côté Client

- Spécification de l'instance de l'ITSM cible, authentification et validation réseau.
- Validation du déclencheur d'accueil proactif et des conditions de déploiement Teams.
- Procédure d'arrivée réelle (étapes, délais, qui prévenir en cas de retard) et source de la déclaration RH, pour remplacer les échéances indicatives de la frise.
- Choix du site SharePoint « Support IT » à indexer (cible : Foundry IQ / indexeur SharePoint vers AI Search).
- Validation budgétaire (`docs/securite/couts.md`).

## Vérifier

```powershell
.venv\Scripts\python.exe -m pytest -q
# Recherche documentaire déployée (backend, erreur éventuelle, citations)
# corps : {"task":"knowledge_probe","query":"le VPN ne se connecte pas"}
```
