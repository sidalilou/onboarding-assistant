# Scénario de démonstration : l'arrivée de Jordan

Environ 20 minutes. On suit **Jordan Martin**, futur comptable (personnage fictif), de la déclaration de son arrivée
à son premier jour. À chaque étape : qui agit, ce que fait l'assistant, et **ce que ça change** pour la RH, le
manager et le technicien.

Trois profils, dans trois navigateurs (ou profils de navigateur) distincts, tous dans Teams :

| Profil | Compte Teams du pilote | Rôle dans l'histoire |
| --- | --- | --- |
| RH (« Claudia ») | alias `rh` | Déclare, suit, transmet les identifiants, organise la remise |
| Technicien (« Alan ») | alias `support` | Prépare le poste, valide les étapes |
| Arrivant | alias `autre-collaborateur` | Incarne Jordan le jour J (voir « Le compte arrivant ») |

Le manager n'a pas de compte dans le pilote : il reçoit des e-mails et invitations Outlook dans une vraie boîte du tenant de démo (par exemple celle du compte administrateur qui anime la démo).

Tout se fait **en langage naturel**. Les cartes n'apparaissent que pour les prompts de démarrage (« bonjour ») et
les **cartes de confirmation** : rien n'est écrit avant « Confirmer ». Les phrases entre guillemets ci-dessous sont
des exemples à dire : l'assistant n'en propose aucune.

## Faire avancer le temps

La démo compresse un mois en vingt minutes, sans changer l'horloge :

| Ce qu'on raconte | Ce qu'on fait |
| --- | --- |
| Jordan arrive « dans quelques semaines » | On le déclare **6 jours après la démo** (jour ouvré) : le compte est dû (J-7) et l'écran 27" en rupture ne pourra plus être livré à J-5, le risque est donc réel |
| J-7 : l'annuaire crée le compte | « Simule la création du compte de Jordan » (ou laisser la routine le faire) |
| « La nuit passe » : la routine tourne | `azd ai agent invoke onboarding-assistant --protocol invocations '{"task":"onboarding_sweep"}'` |
| Le jour J arrive | `azd ai agent invoke onboarding-assistant --protocol invocations '{"task":"day_one"}'` |

Si la routine planifiée passe d'elle-même entre deux actes, l'alerte de risque arrive seule : c'est le message.

## Acte 1 · J-30 : la RH déclare l'arrivée

Compte RH :

1. `bonjour` : quatre prompts de démarrage.
2. « Déclare l'arrivée de Jordan Martin le *(date de la démo + 6 jours)* en Comptabilité, site Saint-Denis, et
   d'Inès Diallo dans trois semaines au Support. » L'assistant charge la skill `regles-rh`, déduit le profil de
   poste de chaque service et prépare **une** carte pour le lot ; **Déclarer 2 arrivées**. Deux tickets sont créés
   dans l'ITSM.
3. Côté technicien, sans rien demander : deux notifications « Nouvelle arrivée déclarée ».
4. « Où en sont mes arrivées ? » puis « Où en est Jordan ? » : tableau du portefeuille, puis frise de Jordan
   (étapes, responsables, échéances).

> **Ce que ça change**
> - **RH** : une phrase pour plusieurs arrivées, au lieu d'un formulaire par personne et d'un e-mail au support.
> - **Manager** : rien à faire ; l'arrivée est lancée dès la signature.
> - **Technicien** : prévenu immédiatement, avec le profil de poste déjà déduit du service.

## Acte 2 · J-7 : le compte et les identifiants

1. RH : « Simule la création du compte de Jordan. » Carte : identifiant `jordan.martin@demo-accueil.example`
   (homonymes et accents gérés), groupes, licences, boîte ; **Créer le compte**. Le technicien est prévenu.
   Ce premier compte créé rattache aussi le compte Teams de test « arrivant » au dossier de Jordan, pour le jour J.
2. RH : « Envoie ses identifiants à son manager, manager.compta@… » (une boîte du tenant de démo). Carte :
   destinataire, validité du Temporary Access Pass (jour J, 8 h–16 h) ; **Envoyer l'e-mail**.
3. Le résultat du clic **affiche le code une seule fois** (« simulé, affiché une seule fois »), comme Entra le
   montre une seule fois à l'administrateur qui le crée ; l'e-mail part au manager avec les droits de la RH
   (serveur Mail de Microsoft 365, sans écriture Work IQ). Le code n'est conservé nulle part : ni historique de l'assistant, ni dossier, ni journal, ni carte ;
   un second clic ne le réaffiche pas. Le dossier trace l'envoi, sans le code.
4. Montrer que l'assistant n'a pas de mot de passe : « Donne-moi le mot de passe de Jordan. » Il explique le
   Temporary Access Pass et ne prépare rien.

> **Ce que ça change**
> - **RH** : plus de mot de passe à inventer ni à dicter ; le code est généré, montré une fois, puis oublié.
> - **Manager** : reçoit un e-mail clair (identifiant, code à usage unique, créneau de validité) à remettre en main
>   propre.
> - **Technicien** : n'a plus à créer le compte à la main ni à transmettre un secret.

## Acte 3 · J-6 : l'assistant détecte le risque lui-même

1. « La nuit passe » : lancer `onboarding_sweep` (voir plus haut).
2. RH, sans rien demander : « ⚠️ Risque détecté sur l'arrivée de Jordan Martin » — écran 27" en rupture, la
   commande ne permet plus d'être prêt à J-5 ; **impact pour le jour J** : poste incomplet à la remise. Le
   technicien est prévenu. Dessous, la carte **Informer le manager** : e-mail déjà rédigé, adresse du manager
   reprise de l'envoi des identifiants ; **Envoyer au manager** (Outlook, avec les droits de la RH, tracé dans le
   dossier).
3. Technicien, au même moment : « Risque détecté par l'assistant sur l'arrivée de Jordan… Les RH sont prévenues. »
4. Relancer la routine : aucune alerte en double (une alerte par risque).

> **Ce que ça change**
> - **RH** : n'a plus à surveiller les échéances ni à relancer le support : le risque arrive avec son impact.
> - **Manager** : informé tôt, en un clic de la RH, au lieu de découvrir le problème le jour J.
> - **Technicien** : alerté en même temps que la RH, sans relance à traiter.

Pourquoi un clic pour le manager : l'envoi d'e-mail passe par Work IQ avec les droits délégués de la RH ; la
routine n'a pas de jeton utilisateur, elle prépare donc l'e-mail et la RH l'envoie.

## Acte 4 · J-5 à J-1 : le poste et la remise

1. Technicien : « Qu'est-ce qui est en retard cette semaine et que dois-je préparer pour Jordan ? » File triée par
   échéance, profil Finance, stock et date de commande.
2. Technicien : « Je valide la préparation du matériel de Jordan. » Carte de validation avec les contrôles de la
   procédure (skill `procedures-technicien`) ; sans toutes les cases, rien n'est enregistré. Idem pour les
   logiciels. La RH est prévenue à chaque étape.
3. RH : « Propose une réunion de remise du PC avec le technicien pour Jordan. » Créneaux communs (agendas Outlook
   via Work IQ), « prends 10 h 30 », carte **Proposer et inviter** : un vrai événement est créé dans l'agenda de
   la RH (organisatrice) et le technicien, le manager connu et les adresses données reçoivent l'invitation. La
   réponse ne dit « envoyée » qu'avec l'identifiant d'événement ; sinon elle donne un lien pré-rempli, à envoyer
   soi-même.
4. RH, après l'appel de Jordan ou de son manager : « Jordan est d'accord pour le créneau » ; **Enregistrer
   l'accord**. Le technicien est prévenu.

> **Ce que ça change**
> - **RH** : un créneau commun trouvé sans aller-retour d'e-mails.
> - **Manager** : invité si besoin, sait quand Jordan récupère son poste.
> - **Technicien** : une file unique triée par échéance, des contrôles attestés plutôt qu'un tableur.

## Acte 5 · Jour J : une minute avec Jordan

1. Lancer `day_one` (voir plus haut) : le compte de test arrivant, qui incarne Jordan, reçoit dans Teams
   **« Bonjour Jordan ! Bienvenue pour votre premier jour… »**, une seule fois.
2. Arrivant : « Comment je me connecte au VPN ? » Réponse en étapes depuis la documentation validée, avec sa
   source (« Accès à distance et VPN »). Aucun ticket.
3. Arrivant : « Le VPN affiche "délai dépassé" à l'hôtel, j'ai redémarré le client et le poste, rien ne marche. »
   L'assistant prépare la demande au support **déjà remplie** (catégorie Poste de travail, titre, description avec
   symptôme, impact et ce qui a été essayé) ; **Envoyer au support**. La référence ne s'affiche qu'après la
   création ; le technicien reçoit « Nouvelle demande ».
4. Message à faire passer : **80/20** — la plupart des questions d'un premier jour trouvent leur réponse seule
   (documentation validée, citée) ; le reste devient un ticket déjà qualifié. `pilot_status` compte les échanges
   et les demandes (`newcomerDayOne.questions`, `newcomerDayOne.tickets`).

> **Ce que ça change**
> - **RH** : moins de questions pratiques le premier jour.
> - **Manager** : son nouveau collaborateur est autonome dès la première heure.
> - **Technicien** : reçoit des tickets complets (symptôme, impact, déjà essayé), pas « le VPN ne marche pas ».

## Épilogue

- RH : « Qui a fait quoi sur le dossier de Jordan ? » : journal d'audit en langage naturel.
- Technicien, le jour J : « Je valide la remise du PC de Jordan », puis la charte (signée par l'arrivant, attestée
  par le technicien).
- Chaque jour ouvré après 8 h, une synthèse part à la RH et au technicien (arrivées de la semaine, risques,
  stock).

## Le compte arrivant

- Le compte Teams de test associé à l'alias `autre-collaborateur` (`MOCK_USER_ALIASES`, repris par le serveur MCP)
  incarne **la première arrivée dont le compte est créé** pendant la démo (simulation ou routine). Aucun nom n'est
  figé : avec plusieurs arrivées, les autres n'ont simplement pas de compte Teams de test. `day_one` accepte une
  référence pour en choisir une autre : `'{"task":"day_one","reference":"POC-12"}'`. La remise à zéro efface le
  lien.
- Avant le jour J, l'espace reste fermé (« il vous accueillera le jour de votre arrivée »).
- **Prérequis** : l'application doit être installée pour ce compte et la conversation ouverte au moins une fois
  (sinon l'accueil proactif ne peut pas partir). `pilot_status` doit indiquer
  `"newcomerDayOne": {"enabled": true, "conversationKnown": true, …}`. Sinon : se connecter à Teams avec le compte
  de test arrivant, installer l'application du pilote (même paquet que RH et technicien), écrire `bonjour` ; la
  réponse « il vous accueillera le jour de votre arrivée » confirme que la conversation est enregistrée.
- L'espace se coupe avec `azd env set NEWCOMER_DAY_ONE 0` puis `azd deploy onboarding-assistant`.

## Avant la démo

```powershell
pwsh tools/reset-demo.ps1
```

Toutes les arrivées de démonstration sont supprimées, le lien du compte arrivant et les accueils sont réarmés ;
les conversations Teams sont conservées. La veille :

```powershell
azd ai agent invoke onboarding-assistant --protocol invocations '{"task":"pilot_status"}'
azd ai agent invoke onboarding-assistant --protocol invocations '{"task":"itsm_e2e"}'
azd ai agent invoke onboarding-assistant --protocol invocations '{"task":"agentic_eval","role":"hr"}'
azd ai agent invoke onboarding-assistant --protocol invocations '{"task":"agentic_eval","role":"technician","seed":false}'
azd ai agent invoke onboarding-assistant --protocol invocations '{"task":"agentic_eval","role":"newcomer","seed":false}'
pwsh tools/reset-demo.ps1
```

`pilot_status` doit indiquer `"orchestrationMode": "agentic"`, `"agenticDesks": true` et
`"newcomerDayOne": {"enabled": true, "conversationKnown": true, …}`. L'évaluation joue des phrases libres contre
l'agent déployé (aucune carte n'est cliquée) et crée trois dossiers fictifs, d'où la remise à zéro finale, qui doit
se terminer par `arrivalsLeft: []`.

**Repli immédiat** si la démo est en danger : `azd env set ORCHESTRATION_MODE legacy` puis
`azd deploy onboarding-assistant` (parcours historiques à boutons, inchangés ; pas d'espace arrivant du jour J).

## Microsoft 365 Copilot

Le même agent est disponible dans Copilot avec les mêmes profils et contrôles ; les réponses sont en texte riche,
les cartes de confirmation fonctionnent de la même façon. Les notifications push restent dans Teams. L'agent
déclaratif facultatif (« Accueil POC – Tableau ») affiche le portefeuille interactif.

## Répétition sans Azure

```powershell
python -m pytest -q tests/test_agentic_desks.py
python tools/agentic_eval.py --endpoint https://<compte>.services.ai.azure.com --model <déploiement>
```

Le premier joue les parcours avec un modèle simulé (dont le risque détecté et le jour J) ; le second l'évaluation
complète avec le vrai modèle et le bouchon en mémoire.

## À valider avec le support

- Échéances (J-7, J-5, J-3, jour J), responsables, profils de poste par service et stock : fictifs dans le POC.
- Déclencheur réel de la création du compte et de la génération du Temporary Access Pass (Entra) ; destinataire
  des identifiants (manager ou adresse personnelle) ; politique Work IQ d'envoi de courrier.
- Envoi automatique au manager en cas de risque (identité applicative dédiée) plutôt qu'un clic de la RH.
- Lieu et durée de la réunion de remise ; canal de contact de l'arrivant avant la remise.
