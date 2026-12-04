# Scénario de démonstration

Environ 20 minutes, **deux profils** dans deux navigateurs (ou profils) distincts : **RH** (« Claudia ») et
**technicien du support** (« Alan »). L'arrivant n'a pas de poste pendant l'onboarding : il n'utilise pas
l'assistant (espace désactivé, `NEWCOMER_SPACE=0`) ; son manager ou son adresse personnelle reçoivent ce qui le
concerne.

Tout se fait **en langage naturel**, dans Teams ou dans Microsoft 365 Copilot (volet Agents). Les cartes
n'apparaissent que pour deux usages : les prompts de démarrage (« bonjour ») et les **cartes de confirmation**
avant toute écriture (brouillon vérifié, jeton à usage unique, rien n'est écrit avant « Confirmer »).

| Étape | Responsable | Comment |
| --- | --- | --- |
| Déclaration d'une ou plusieurs arrivées | RH | Phrase libre, lot possible, une seule carte pour le lot |
| Création du compte (identifiant, groupes, licences, boîte) | Automatisation de l'annuaire à J-7 (simulée) | Routine ; « simule la création du compte » pour ne pas attendre |
| Transmission des identifiants | RH | Temporary Access Pass envoyé au manager par e-mail (Work IQ), jamais affiché |
| Préparation du matériel et des logiciels | Technicien | File triée par échéance, poste déduit du service, stock vérifié |
| Retard, relance | Technicien signale, RH relance | L'agent rédige, la personne confirme |
| Réunion de remise | RH organise avec le technicien | Créneaux communs (Work IQ), invitation Outlook |
| Accord de l'arrivant | RH l'enregistre (téléphone, manager) | Jamais « confirmé » avant cet accord |
| Remise du PC et charte | Technicien, au rendez-vous | Contrôles à cocher sur la carte de validation |

## Avant la démo

```powershell
pwsh tools/reset-demo.ps1
```

Toutes les arrivées de démonstration sont supprimées ; les conversations Teams sont conservées. La veille :

```powershell
azd ai agent invoke onboarding-assistant --protocol invocations '{"task":"pilot_status"}'
azd ai agent invoke onboarding-assistant --protocol invocations '{"task":"itsm_e2e"}'
azd ai agent invoke onboarding-assistant --protocol invocations '{"task":"agentic_eval","role":"hr"}'
azd ai agent invoke onboarding-assistant --protocol invocations '{"task":"agentic_eval","role":"technician","seed":false}'
pwsh tools/reset-demo.ps1
```

`pilot_status` doit indiquer `"orchestrationMode": "agentic"` et `"agenticDesks": true`. L'évaluation joue
33 phrases libres contre l'agent déployé (aucune carte n'est cliquée) ; elle crée trois dossiers fictifs, d'où
la remise à zéro finale.

**Repli immédiat** si la démo est en danger : `azd env set ORCHESTRATION_MODE legacy` puis
`azd deploy onboarding-assistant` (parcours historiques à boutons, inchangés).

## Acte 1 : les RH déclarent plusieurs arrivées et suivent leur portefeuille

Compte RH :

1. `bonjour` : carte d'accueil avec quatre prompts cliquables (ou les démarreurs du manifeste).
2. « Déclare l'arrivée de Jordan Martin le 5 janvier en Comptabilité, site Saint-Denis, et d'Inès Diallo le
   12 janvier au Support. » L'agent charge la skill `regles-rh`, prépare **une** carte récapitulant le lot
   (profil de poste déduit du service) ; **Déclarer 2 arrivées**. Deux tickets sont créés dans l'ITSM ; le
   technicien reçoit deux notifications texte.
3. « Où en sont mes arrivées ? Qui est en retard ? » : tableau Markdown (J-x, avancement, compte, retards),
   puis « Où en est Jordan ? » : frise en texte, avec responsables et échéances.
4. Question RH documentaire (facultatif) : « Quelle est notre procédure d'accueil d'un alternant ? » : Work IQ
   cherche dans Microsoft 365 avec les droits de la RH et cite ses sources.

## Acte 2 : compte simulé, identifiants, préparation du poste

1. RH : « Simule la création du compte de Jordan. » Carte : identifiant `jordan.martin@demo-accueil.example`
   (homonymes et accents gérés), groupes, licences, boîte ; **Créer le compte**. La RH obtient le nom
   d'utilisateur ; le technicien est prévenu.
2. RH : « Envoie ses identifiants à son manager, manager.compta@… » (adresse d'une boîte du tenant de démo).
   Carte : destinataire, validité du Temporary Access Pass (jour J, 8 h–16 h) ; **Envoyer l'e-mail**. Le code
   est généré à l'envoi, envoyé par Work IQ avec les droits de la RH, puis oublié : il n'apparaît ni dans le
   chat, ni dans les cartes, ni dans le dossier, ni dans les journaux. Si la politique du tenant refuse l'envoi,
   un brouillon est déposé dans les Brouillons Outlook ; si le brouillon est refusé aussi, le code sera remis en
   présentiel. L'envoi est tracé dans le dossier, sans le code.
3. Technicien : « Qu'est-ce qui est en retard cette semaine et que dois-je préparer pour Jordan ? » L'agent
   enchaîne file des préparations, dossier et préparation du poste : profil Finance, « Écran 27" : rupture,
   commander avant le … ».
4. Technicien : « Signale un retard sur Jordan : écran en rupture, livraison jeudi » ; carte (motif modifiable)
   ; **Prévenir les RH**. RH : notification, puis « relance le support pour Jordan » : l'agent rédige la
   relance, la RH la confirme.
5. Technicien : « Je valide la préparation du matériel de Jordan. » Carte de validation avec les contrôles de la
   procédure (skill `procedures-technicien`) ; sans toutes les cases, rien n'est enregistré. Idem pour les
   logiciels.

## Acte 3 : réunion de remise et jour J

1. RH : « Propose une réunion de remise du PC avec le technicien pour Jordan. » L'agent lit les agendas (Work
   IQ, sinon heures ouvrées), propose des créneaux le jour de l'arrivée ; « prends 10 h 30 » ; carte
   **Proposer et inviter** : créneau tracé « proposé » dans le dossier et invitation Outlook (RH, technicien,
   adresse du manager si fournie).
2. RH, après l'appel de l'arrivant ou de son manager : « Jordan est d'accord pour le créneau » ; carte
   **Enregistrer l'accord** ; le technicien est prévenu, la frise passe à « rendez-vous confirmé ».
3. Pack d'accueil (facultatif) : « Prépare un e-mail de bienvenue à son manager et propose un parrain » ; carte
   e-mail à confirmer, parrain choisi dans la liste fictive du service.
4. Jour J, technicien : « Je valide la remise du PC de Jordan », puis la charte (signée par l'arrivant,
   attestée par le technicien).
5. « Qui a fait quoi sur le dossier de Jordan ? » : journal d'audit en langage naturel.

## Proactif

La routine `onboarding_sweep` crée les comptes à J-7 (simulation), alerte la RH des échéances dépassées (avec la
relance prête à rédiger) et envoie une fois par jour ouvré, après 8 h, une **synthèse** à la RH (arrivées de la
semaine, risques, actions suggérées) et au technicien (échéances, ruptures de stock).

## Microsoft 365 Copilot

Le même agent est disponible dans Copilot avec les mêmes profils et contrôles ; les réponses sont en texte riche,
les cartes de confirmation fonctionnent de la même façon. Les notifications push restent dans Teams. L'agent
déclaratif facultatif (« Accueil POC – Tableau ») affiche le portefeuille interactif.

## Répétition sans Azure

```powershell
python -m pytest -q tests/test_agentic_desks.py
python tools/agentic_eval.py --endpoint https://<compte>.services.ai.azure.com --model <déploiement>
```

Le premier joue les parcours avec un modèle simulé ; le second l'évaluation complète avec le vrai modèle et le
bouchon en mémoire.

## À valider avec le support

- Échéances (J-7, J-5, J-3, jour J), responsables, profils de poste par service et stock : fictifs dans le POC.
- Déclencheur réel de la création du compte et de la génération du Temporary Access Pass (Entra) ; destinataire
  des identifiants (manager ou adresse personnelle) ; politique Work IQ d'envoi de courrier.
- Lieu et durée de la réunion de remise ; canal de contact de l'arrivant avant la remise.
