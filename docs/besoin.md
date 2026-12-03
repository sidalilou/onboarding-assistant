# Synthèse du besoin (cahier des charges v0.1, anonymisé)

Assistant Teams centré sur l'accueil et l'accompagnement des nouveaux arrivants, le suivi de leur
préparation et de leurs demandes de support. Pilote limité à un petit groupe d'utilisateurs autorisés,
données fictives.

## Les 6 étapes prioritaires

| # | Étape | Règle de comportement vérifiable |
| --- | --- | --- |
| 1 | **Préparer une arrivée** | Les RH déclarent l'arrivée (nom de test, date, service, lieu, compte pilote) : un ticket est créé dans l'ITSM. Le dossier suit le compte (automatisation à J-7), le matériel et les logiciels (technicien), la remise du PC et la charte (jour J). L'agent ne crée **jamais** de dossier de lui-même. |
| 2 | **Accueillir dans Teams** | Message proactif dès que le compte existe (avant, le nouvel arrivant n'a rien ; déclencheur à valider), **jamais envoyé deux fois**, lisible sans poste (Teams mobile ou web). |
| 3 | **Guider** | Lit l'avancement **réel** du dossier, propose la prochaine étape, répond à partir de documents validés **en citant la source**. |
| 4 | **Qualifier une demande** | Recueille le besoin, affiche un **brouillon** (catégorie, titre, description) et attend la **confirmation** avant de créer le ticket. |
| 5 | **Suivre la demande** | La référence du ticket n'apparaît **qu'après création réussie**. Les notes internes du support restent invisibles. |
| 6 | **Préparer la remise du PC** | Les RH proposent un créneau ; le nouvel arrivant le valide dans sa conversation. Un créneau proposé n'est **jamais** présenté comme une réservation confirmée avant son accord. |

**Hors périmètre** : modification de comptes, droits, MFA, logiciels, équipements. Impression,
Outlook, accès et installations logicielles : plus tard.

## Retour d'atelier (27/11)

- Les RH déclarent l'arrivée dans l'assistant, qui crée le ticket dans l'ITSM.
- Les RH suivent une frise d'avancement plutôt qu'une longue conversation, puis l'assistant leur propose la
  réunion de remise.
- Le nouvel arrivant valide lui-même le créneau dans la conversation. Il n'a pas accès à un poste avant la
  remise : c'est la RH qui pilote jusque-là.
- Les processus, délais et responsabilités opérationnelles restent à valider avec le support.

## Premier jalon

1. Afficher dans Foundry l'avancement réel du dossier fictif **POC-10** (2/5 → 3/5 → 2/5) pour un
   utilisateur autorisé.
2. Créer un ticket après confirmation.
3. Exposer le même parcours dans Teams.
4. Ensuite seulement : l'accueil proactif.

## État côté client

- Socle de ticketing local (PostgreSQL, rôles collaborateur / support, IIS, authentification Windows),
  testé sur le dossier fictif POC-10. Il ne remplace pas l'ITSM cible du client.
- En attente côté client : spécification de l'instance ITSM cible et validation réseau.
- Le client demande modèle, ressources minimales et coûts (fixes / à l'usage) avant tout
  déploiement payant. La décision budgétaire reste chez le client.

## Questions ouvertes

1. Approche Foundry recommandée ; place d'Autopilot, Routines et Work IQ (disponibilité, licences, limites).
2. Authentification de l'agent et application des droits de l'utilisateur Teams.
3. Connexion sécurisée Azure → API sur site.
4. Accueil proactif dans Teams.

Réponses : [architecture](architecture.md), [décisions](decisions/) et [sécurité](securite/).
