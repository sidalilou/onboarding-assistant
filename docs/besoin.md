# Synthèse du besoin (cahier des charges v0.1, anonymisé)

Assistant Teams centré sur l'accueil et l'accompagnement des nouveaux arrivants, le suivi de leur
préparation et de leurs demandes de support. Pilote limité à un petit groupe d'utilisateurs autorisés,
données fictives.

## Les 6 étapes prioritaires

| # | Étape | Règle de comportement vérifiable |
| --- | --- | --- |
| 1 | **Préparer une arrivée** | Le support crée le dossier (compte, matériel, logiciels, charte, remise du PC). L'agent ne le fait **jamais**. |
| 2 | **Accueillir dans Teams** | Message proactif dès qu'une arrivée est enregistrée (déclencheur à valider), **jamais envoyé deux fois**. |
| 3 | **Guider** | Lit l'avancement **réel** du dossier, propose la prochaine étape, répond à partir de documents validés **en citant la source**. |
| 4 | **Qualifier une demande** | Recueille le besoin, affiche un **brouillon** (catégorie, titre, description) et attend la **confirmation** avant de créer le ticket. |
| 5 | **Suivre la demande** | La référence du ticket n'apparaît **qu'après création réussie**. Les notes internes du support restent invisibles. |
| 6 | **Préparer la remise du PC** | Un créneau proposé n'est **jamais** présenté comme une réservation confirmée dans l'agenda. |

**Hors périmètre** : modification de comptes, droits, MFA, logiciels, équipements. Impression,
Outlook, accès et installations logicielles : plus tard.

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
