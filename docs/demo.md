# Scénario de démonstration

Environ 20 minutes, en trois actes, avec trois comptes de test connectés dans trois navigateurs (ou profils)
distincts : **RH** (« Claudia »), **technicien** (« Alan ») et **nouvel arrivant** (« Camille », persona
fictive). Chacun ne fait que ce que fait son métier :

| Étape | Responsable | Où, sur quel appareil |
| --- | --- | --- |
| Déclaration de l'arrivée (ticket créé dans l'ITSM) | RH | Teams, sur son PC |
| Création du compte, à J-7 | Automatisation de l'annuaire (simulée) | Aucune action ; le technicien voit l'étape se cocher |
| Préparation du matériel, installation des logiciels | Technicien | Teams, sur son PC |
| Alerte de retard, relance du support | Technicien signale, RH relance | Teams, sur leurs PC |
| Proposition de la réunion de remise | RH (créneaux communs via Work IQ) | Teams, sur son PC |
| Réponse au créneau | Nouvel arrivant (repli : RH, accord par téléphone) | Teams mobile ou web : il n'a pas encore de poste |
| Invitation Outlook | RH, après l'accord seulement | Teams, sur son PC |
| Remise du PC | Technicien, au rendez-vous confirmé | En présentiel |
| Signature de la charte | Nouvel arrivant, attestée par le technicien | Sur le poste remis, le jour J |
| Premières demandes au support | Nouvel arrivant | Sur son poste, après la remise |

Le nouvel arrivant ne reçoit rien avant la création de son compte. Entre J-7 et la remise, il ne reçoit
que deux messages courts (accueil, puis proposition de créneau), lisibles sur Teams mobile ou web. Les
fonctions qui exigent le poste (demandes au support, guide détaillé du jour J) ne sont mises en avant
qu'après la remise.

## Avant la démo

```powershell
pwsh tools/reset-demo.ps1
```

Le script remet le dossier pilote à zéro et réarme l'accueil ; les conversations Teams sont conservées.
Avec la passerelle ITSM (`ITSM_MODE=mcp`, ADR-006), le dossier vit dans le serveur MCP, dans un stockage
persistant : redémarrer le serveur MCP ne remet rien à zéro, seule la réinitialisation le fait.

La veille, vérifier la chaîne Teams → agent → serveur MCP → stockage et les droits de chaque profil :

```powershell
azd ai agent invoke onboarding-assistant --protocol invocations '{"task":"itsm_e2e"}'
```

Toutes les étapes doivent être `"ok": true` (déclaration RH, RH sans droit sur les étapes techniques,
proposition par les RH, refus de proposition par le nouvel arrivant, acceptation par le nouvel arrivant...).
La sonde remet la démo à zéro en fin de parcours.

## Acte 1 : les RH déclarent l'arrivée

Compte RH, sur PC, conversation avec l'agent dans Teams :

1. Écrire `bonjour` : tableau de bord RH (arrivées suivies, retards, qui fait quoi).
2. Cliquer **Déclarer l'arrivée de Camille (démo)** (variante en langage naturel : « Déclare l'arrivée de
   Jordan Martin le 5 janvier, service Comptabilité »). Un aperçu s'affiche ; rien n'est créé avant
   **Déclarer cette arrivée**.
3. La frise apparaît : « Arrivée déclarée : POC-0001 (ticket créé dans l'ITSM) », une ligne par étape avec
   son **responsable** et son échéance (compte J-7 automatique, matériel J-5, logiciels J-3, remise du PC et
   charte le jour J). Les RH ne valident aucune étape : la frise remplace la longue conversation.

Côté technicien, la notification « Nouvelle arrivée déclarée par les RH » arrive. Côté nouvel arrivant :
rien, il n'a pas encore de compte.

## Acte 2 : le compte, la préparation du PC, un retard

Compte technicien, sur PC :

1. Cliquer **Ouvrir le dossier**. L'étape en cours est « Création du compte » : responsable
   « automatisation de l'annuaire, à J-7 », sans bouton de validation.
2. Pour ne pas attendre J-7, cliquer **Simuler l'automatisation J-7 (démo)**. En production, la routine
   `onboarding_sweep` le fait d'elle-même quand J-7 est atteint (aucun compte réel n'est créé).
   - Nouvel arrivant (Teams mobile ou web) : message d'accueil court, sans bouton « J'ai besoin d'aide ».
   - RH : « Compte de Camille créé par l'automatisation de l'annuaire », frise à jour.
3. Sur « Préparation du matériel », cliquer **Signaler un retard**, motif « Matériel en rupture », précision
   « livraison jeudi », puis **Prévenir les RH**.
4. Compte RH : l'alerte arrive, la frise passe en rouge. **Relancer le support**, ajuster le message,
   **Envoyer la relance** : le technicien est notifié, aucune étape ne change.
5. Compte technicien : cocher les contrôles et **Valider : Préparation du matériel** (sans tous les
   contrôles, rien n'est enregistré). Pour les logiciels, **Lancer l'installation (simulation)** affiche le
   journal, puis valider avec les contrôles.
6. Compte RH : « Le PC est prêt : proposez la réunion de remise à Camille ». Le nouvel arrivant n'a rien
   reçu pour ces étapes techniques.

## Acte 3 : la réunion de remise, la charte, la première demande

1. Compte RH : **Proposer la réunion de remise (Work IQ)**. L'agent lit les disponibilités de la RH, du
   nouvel arrivant et du technicien avec les droits délégués de la RH (sinon, créneaux sur les heures
   ouvrées), le jour de l'arrivée en priorité. Choisir un créneau, relire l'aperçu, puis **Envoyer la
   proposition à Camille**. La frise affiche « créneau proposé, en attente de la réponse du nouvel
   arrivant » ; rien n'est réservé et aucune invitation n'est envoyée.
2. Compte technicien : « Les RH proposent la réunion de remise du PC à Camille... Vous y êtes invité ».
3. Compte nouvel arrivant, sur Teams mobile (ou web) : la carte « Remise de votre poste de travail »
   indique « Créneau proposé par les RH, non réservé dans votre agenda ». Cliquer **Ce créneau me convient**
   (ou **Proposer un autre créneau** avec ses disponibilités : les RH sont prévenues et reproposent).
4. RH et technicien sont notifiés : « Camille a accepté le créneau de remise ». La frise passe à
   « rendez-vous confirmé ». Compte RH : **Envoyer l'invitation Outlook (Work IQ)** ; l'événement est créé
   dans l'agenda de la RH et Outlook invite Camille et le technicien. Si la politique Work IQ refuse
   l'écriture, une invitation Outlook pré-remplie s'ouvre.
5. Repli à montrer si besoin : si le nouvel arrivant ne répond pas, la RH l'appelle puis clique
   **Confirmer pour Camille (accord par téléphone)** ; la confirmation est tracée dans le dossier « par les RH
   pour le nouvel arrivant » et Camille en est informée.
6. Jour J, compte technicien : **Valider : Remise du PC** (identité, première connexion et MFA, tests),
   puis **Valider : Signature de la charte informatique**, signée par Camille sur le poste remis et attestée
   par le technicien.
7. Compte nouvel arrivant, désormais sur son poste : **Mon premier jour** affiche le guide complet ; les
   boutons « Mes demandes » et « J'ai besoin d'aide » apparaissent. « Je n'arrive pas à ouvrir Outlook » :
   l'agent cherche d'abord dans la base documentaire, puis propose un brouillon de demande ; la référence
   n'apparaît qu'après **Confirmer**, et le technicien reçoit « Nouvelle demande ».

## Recherche Microsoft 365 (facultatif)

RH ou technicien, question libre : « Où est la procédure MFA ? », « Cherche le modèle de lettre d'accueil ».
Work IQ répond avec ses sources (SharePoint, OneDrive, Outlook, Teams), limitées à ce que la personne peut
déjà lire. Au premier usage, une carte **Autoriser** demande le consentement, puis **Réessayer**.

## Microsoft 365 Copilot

Le même agent est disponible dans Copilot (m365.cloud.microsoft/chat, volet **Agents**), avec les mêmes
profils, données et contrôles ; les notifications push restent dans Teams. Avec l'agent déclaratif
facultatif (« Accueil POC – Tableau ») : « Affiche mon tableau d'onboarding ». La frise y montre aussi le
responsable de chaque étape et l'état de la réunion de remise ; le nouvel arrivant n'y voit le formulaire de
demande qu'après la remise.

## Commandes utiles

| Commande | Profil | Effet |
| --- | --- | --- |
| `bonjour` | RH, technicien | Tableau de bord |
| `dossier` | technicien | Rouvre le dossier actif |
| `frise` | RH | Frise du dossier actif |
| `reset` | nouvel arrivant | Efface l'historique de conversation (le dossier est conservé) |
| `azd ai routine dispatch onboarding-sweep-demo` | poste de démo | Balayage : compte à J-7, points au nouvel arrivant, échéances dépassées |

## Répétition sans Azure

```powershell
python -m pytest -s -q tests/test_parcours_trois_profils.py
```

Le terminal déroule les trois actes avec le bouchon, les vrais espaces RH et technicien et un modèle simulé.

## À valider avec le support

- Échéances (J-7, J-5, J-3, jour J) et responsables de chaque étape : indicatifs dans le POC.
- Déclencheur réel de la création du compte (automatisation de l'annuaire à partir de la date saisie par
  les RH) et moyen pour l'assistant d'en être informé ; ici, simulé par la routine.
- Qui organise la réunion de remise et où elle a lieu ; durée du rendez-vous ; présence du technicien.
- Canal de contact du nouvel arrivant avant la remise (Teams mobile avec son compte, ou messagerie
  personnelle) et usage du repli « accord par téléphone ».
- Signature de la charte : support électronique ou papier, et qui l'atteste.
