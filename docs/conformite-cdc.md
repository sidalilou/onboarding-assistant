# Conformité au cahier des charges du POC (v0.1)

Chaque critère est relié aux tests ou preuves qui le couvrent. Légende : ✅ couvert et testé · 🟡 démontré sur le pilote, cible à valider · ⏳ dépend du Client.

## Parcours prioritaire

| Exigence | État | Mise en œuvre | Preuves |
| --- | --- | --- | --- |
| Préparer une arrivée (nom de test, date, service, lieu, compte pilote ; compte, matériel, logiciels, charte, remise) | ✅ | Déclaration par les RH (ticket créé dans l'ITSM). Compte : automatisation de l'annuaire à J-7, simulée par la routine ou par **Simuler l'automatisation J-7 (démo)**, sans validation manuelle. Matériel et logiciels : une carte par étape côté technicien (procédure, 4 contrôles, preuve attendue, point d'attention), simulation d'installation logicielle sans écriture. Remise du PC validable seulement après l'accord du nouvel arrivant ; charte signée par lui le jour J, sur le poste remis, attestée par le technicien. Déclaration technicien conservée uniquement en repli sans profil RH. | `test_technician_pilot.py` (automatisation, contrôles obligatoires, remise bloquée avant accord, simulation d'installation, cartes expirées/empruntées refusées), `test_hr_pilot.py::test_routine_creates_the_account_at_j_minus_7_like_the_directory_automation` |
| Déclaration par les RH et suivi de l'arrivée (retour de l'atelier de cadrage) | 🟡 | Espace RH : déclaration en langage naturel avec aperçu (ticket créé dans l'ITSM), frise d'avancement avec le responsable de chaque étape et ses échéances (compte J-7 … remise J0), alerte en cas de retard signalé par le technicien ou d'échéance dépassée, relance tracée du support, proposition de la réunion de remise, confirmation pour le nouvel arrivant après un appel (tracée), invitation Outlook après l'accord. Aucune validation d'étape technique. Rôle `rh` du bouchon : extension proposée du contrat, à aligner sur le portail RH du Client. | `test_hr_pilot.py` (droits RH sans droit technicien, responsables affichés, notifications au bon moment, retard puis relance, refus puis nouvelle proposition, accord par téléphone, alerte unique par échéance, routage Teams) |
| Accueillir dans Teams sans doublon | 🟡 | Rien avant la création du compte. À la création du compte (J-7), un message d'accueil court, lisible sur Teams mobile ou web ; ensuite, avant la remise, seulement le créneau proposé puis confirmé. Routine Foundry `onboarding-sweep-demo` (toutes les 5 min) : automatisation du compte simulée à J-7 et changements non encore notifiés. Déclencheur cible (création du compte dans l'annuaire) à valider par le Client. | `test_installation_stores_reference_and_welcomes_once`, `test_autopilot.py`, `test_without_workstation_the_newcomer_only_gets_the_welcome_and_the_handover_slot` |
| Guider : progression réelle et prochaine étape | ✅ | Lecture en direct de l'API (`done/total`, prochaine étape) dans **Mon premier jour**. | `test_premier_jalon.py`, `test_day_one.py` |
| Répondre à partir de documents validés en citant la source ; signaler l'absence de source | ✅ | Base « Support IT » (12 pages : VPN, MFA, impression, messagerie, postes d'exploitation, phishing, télétravail…) indexée dans AI Search (46 passages, analyseur français). Citation « Titre — Section (fichier) ». Les résultats sans terme commun avec la question sont écartés : aucune source n'est inventée. Repli sur la base locale validée si la recherche est indisponible. | `test_alignement_cdc.py` (citation, hors sujet, panne, sonde), `knowledge_probe` en déploiement |
| Qualifier une demande (besoin, symptôme, impact, essais) et présenter catégorie, titre, description avant création | ✅ | Brouillon structuré ; catégorie résolue sur le catalogue ; carte de confirmation. | `test_draft_with_free_category_and_qualification_is_created_after_confirmation`, `test_scenario_3_*` |
| Toute modification du brouillon impose une nouvelle confirmation | ✅ | La clé d'idempotence dépend de la version du brouillon ; elle est figée après la première tentative. | `test_modified_draft_changes_the_key_before_any_attempt_and_is_frozen_after`, `test_modified_confirmation_creates_once_and_replay_returns_same_reference` |
| Référence affichée uniquement après succès de l'API ; reprise = même référence | ✅ | Clé de création stable ; un échec ou une réponse perdue n'est jamais annoncé comme une création. | `test_idempotency_key_survives_a_lost_response`, `test_double_confirmation_creates_a_single_ticket`, `test_uncertain_write_never_confirms_*` |
| Suivi : statut et précisions publiques | ✅ | Détail du ticket et commentaire public après confirmation. | `test_scenario_5_public_comment_requires_confirmation` |
| Notes internes invisibles du collaborateur | ✅ | Filtrage côté API **et** côté client de l'agent ; le MCP ne les expose pas. | `test_internal_content_hidden_from_collaborator`, `test_ticket_detail_is_sanitized_*`, `test_detail_shows_progress_but_never_internal_notes` |
| Demande hors périmètre ne révèle aucune donnée | ✅ | Le ticket d'un autre utilisateur n'est pas divulgué. | `test_other_user_ticket_is_not_disclosed`, `test_other_users_ticket_is_invisible` |
| Remise du PC : créneau proposé jamais présenté comme confirmé | ✅ | Les RH proposent un créneau (statut `proposed`, affiché « proposé, non réservé dans votre agenda ») ; seul le clic du nouvel arrivant « Ce créneau me convient » (ou les RH pour lui, accord par téléphone tracé) le fait passer à `accepted`, affiché « confirmé ». L'invitation Outlook n'est créée qu'après. L'ajout à l'agenda personnel n'est proposé que pour un rendez-vous accepté. | `test_cards.py`, `test_calendar_flow.py`, `test_day_one.py`, `test_mock_contract.py::test_handover_is_proposed_by_hr_and_only_answered_by_the_newcomer_or_hr_on_their_behalf`, `test_workiq_scheduling.py` |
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

## Workflow décrit par le client (atelier du 27/11)

| Aujourd'hui | Dans le POC | Qui | État |
| --- | --- | --- | --- |
| Les RH renseignent nom, prénom et date dans l'espace « nouvel arrivant » du portail ITSM | Les RH déclarent l'arrivée dans l'assistant ; un ticket est créé dans l'ITSM (via la passerelle MCP) | RH | Bouchon ; correspondance avec l'ITSM cible à écrire |
| Une automatisation crée le compte dans l'annuaire une semaine avant l'arrivée | Étape « Création du compte » cochée par l'automatisation à J-7 (simulée par la routine) | Automatisation | Simulée ; source de l'événement à raccorder |
| Le ticket sert à préparer le PC | Matériel et logiciels préparés par le technicien, avec contrôles, retard et relance | Technicien | Démontré et testé |
| Rien d'automatique pour la remise : les RH envoient une invitation Teams quand elles y pensent | Au PC prêt, l'assistant demande aux RH de proposer la réunion ; créneaux communs via Work IQ | RH | Démontré et testé |
| — | Le nouvel arrivant valide le créneau dans sa conversation, depuis Teams mobile ou web | Nouvel arrivant | Démontré et testé |
| — | Frise d'avancement plutôt qu'une longue conversation | RH | Démontré et testé |

Le nouvel arrivant n'a pas accès à un poste avant la remise : il ne reçoit qu'un accueil court et la
proposition de créneau ; les demandes au support et le guide détaillé du jour J sont mis en avant après la
remise. Les RH disposent d'un repli tracé si le nouvel arrivant ne répond pas (accord obtenu par téléphone).

## Points côté Client

- Spécification de l'instance de l'ITSM cible, authentification et validation réseau.
- Validation du déclencheur d'accueil proactif et des conditions de déploiement Teams.
- Procédure d'arrivée réelle (étapes, délais, responsables, qui prévenir en cas de retard) et source de la déclaration RH, pour remplacer les échéances indicatives de la frise (« les processus, délais et responsabilités opérationnelles restent à valider avec le support »).
- Événement de création du compte par l'automatisation de l'annuaire, lieu et organisation de la réunion de remise, canal de contact du nouvel arrivant avant la remise, modalité de signature de la charte.
- Choix du site SharePoint « Support IT » à indexer (cible : Foundry IQ / indexeur SharePoint vers AI Search).
- Validation budgétaire (`docs/securite/couts.md`).

## Vérifier

```powershell
.venv\Scripts\python.exe -m pytest -q
# Recherche documentaire déployée (backend, erreur éventuelle, citations)
# corps : {"task":"knowledge_probe","query":"le VPN ne se connecte pas"}
```
