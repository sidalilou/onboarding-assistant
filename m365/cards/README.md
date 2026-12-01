# Cartes adaptatives

Gabarits Adaptive Cards 1.5 (`msteams.width = Full`, templating `${...}`). L'agent charge chaque gabarit
depuis `CARDS_DIR`, puis ce dossier, puis `src/agent/cards_fallback/`, et le lie à un objet de données dont
la forme est donnée dans `samples/<carte>.data.json`. Les cartes des espaces RH et technicien sont
construites dans le code (`src/agent/hr_desk.py`, `src/agent/technician.py`).

| Carte | Usage | Actions |
| --- | --- | --- |
| `welcome.json` | Accueil proactif | `show_briefing`, `show_handover`, `list_tickets`, `faq`, `start_request` |
| `day-one.json` | Briefing du premier jour : avancement, prochaine étape, créneau proposé, guide sourcé | `show_progress`, `request_other_slot` |
| `onboarding-progress.json` | Avancement réel et prochaine étape | `start_request` |
| `ticket-draft.json` | Brouillon modifiable (`categoryId`, `title`, `description`) | `confirm_ticket`, `cancel_ticket` |
| `ticket-created.json` | Affichée uniquement après une création réussie | `track_ticket` |
| `ticket-status.json`, `my-tickets.json` | Suivi des demandes (sans notes internes) | `track_ticket`, `list_tickets`, `start_request` |
| `comment-draft.json` | Commentaire public à confirmer | `confirm_comment`, `cancel_comment` |
| `handover-slot.json` | Créneau de remise **proposé**, jamais présenté comme confirmé | `request_other_slot` |
| `calendar-preview.json`, `calendar-outlook.json` | Aperçu d'un événement d'agenda, puis repli Outlook | `confirm_calendar_slot` |
| `faq-topics.json` | Sujets fréquents | `faq` |

Règles appliquées par l'agent :

- les valeurs soumises sont revalidées côté serveur (titre de 3 à 200 caractères, description de 1 à 8000) ;
- un brouillon n'est confirmé que par la personne qui l'a créé (`from.aadObjectId`), avec le `draftId` comme
  clé d'idempotence ;
- la carte de brouillon est remplacée par le résultat, ou par un message d'erreur.

`tests/test_cards.py` vérifie le rendu des gabarits et leurs actions.
