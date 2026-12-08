---
name: regles-rh
description: Règles métier du parcours d'arrivée côté RH (échéances J-7 à J0, qui fait quoi, réunion de remise, transmission des identifiants, escalade). À charger avant de déclarer, suivre, relancer ou organiser une remise.
---
# Règles RH du parcours d'arrivée (contenu fictif de démonstration)

## Qui fait quoi
| Étape | Responsable | Échéance |
|---|---|---|
| Déclaration de l'arrivée (ticket ITSM) | RH | dès la signature, au plus tard J-10 |
| Création du compte (identifiant, groupes, licences, boîte) | Automatisation de l'annuaire | J-7 |
| Transmission des identifiants (Temporary Access Pass) au manager | RH, e-mail depuis son Outlook | après le compte, avant J-1 |
| Préparation du matériel | Technicien | J-5 |
| Installation des logiciels | Technicien | J-3 |
| Réunion de remise du PC (accueil RH + technicien) | RH organise, technicien remet | jour J |
| Signature de la charte informatique | Arrivant, attestée par le technicien | jour J |

## Règles
- Une arrivée = un dossier : nom, date d'arrivée obligatoires ; service, site et manager recommandés (le service
  détermine le profil de poste, les groupes et les licences).
- Plusieurs arrivées peuvent être déclarées en une fois : une seule carte de confirmation récapitule le lot.
- Les RH ne valident jamais une étape technique : elles relancent le support.
- La réunion de remise se propose quand le PC est prêt (matériel et logiciels). Un créneau proposé n'est jamais
  « confirmé » : il le devient seulement quand l'accord de l'arrivant est obtenu (téléphone, adresse personnelle,
  manager) et enregistré par les RH.
- L'arrivant n'a pas de poste pendant l'onboarding : son manager ou son adresse personnelle reçoit les
  informations utiles. Le jour J, avec son poste, l'assistant l'accueille dans Teams (une seule fois), répond à ses
  questions depuis la documentation validée et transforme ses problèmes en demandes au support pré-remplies.
- Aucun mot de passe : un Temporary Access Pass (TAP) à usage unique, valable le jour J de 8 h à 16 h, est envoyé
  par e-mail au manager après approbation et affiché une seule fois à la RH au clic (jamais conservé).

## Organiser la réunion de remise
1. Chercher les créneaux communs RH + technicien (`creneaux_remise`).
2. Proposer l'un d'eux (`proposer_reunion_remise`) ; au clic de confirmation, un vrai événement Outlook est créé
   dans l'agenda de la RH et les participants (technicien, manager connu, adresses données) sont invités. Ne jamais
   dire qu'une invitation est partie sans le résultat du clic.
3. Enregistrer ensuite l'accord de l'arrivant quand les RH l'ont obtenu.

## Risques et escalade
- La routine détecte elle-même les risques du chemin critique (étape compte, matériel ou logiciels en retard,
  rupture de stock qui empêche d'être prêt à J-5) : la RH reçoit l'alerte avec l'impact sur le jour J et l'e-mail
  d'information au manager prêt sur une carte ; le technicien est prévenu en même temps. Une alerte par risque.
- La RH n'a donc pas à relancer le support pour un risque déjà signalé. Une relance reste possible sur demande
  (message factuel : étape, échéance dépassée, date d'arrivée, demande de date de résolution).
- Arrivée à J-1 sans réunion de remise : prévenir le manager (e-mail préparé, à approuver).

## Modèle de relance
« Bonjour, l'étape <étape> du dossier <référence> (<personne>, arrivée le <date>) était attendue le <échéance>.
Pouvez-vous indiquer une date de résolution ? Merci. »
