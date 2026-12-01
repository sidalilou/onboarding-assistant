# Scénario de démonstration

Environ 15 minutes, avec trois comptes de test connectés dans trois navigateurs (ou profils) distincts :
**RH**, **technicien** et **nouvel arrivant**. Le dossier pilote est celui de Camille, persona fictive.

Avant de commencer :

```powershell
pwsh tools/reset-demo.ps1
```

Le script remet le dossier pilote à zéro et réarme l'accueil. Les conversations Teams sont conservées.
Avec la passerelle ITSM (`ITSM_MODE=mcp`, ADR-006), le dossier et les demandes vivent dans le serveur MCP,
dans un stockage persistant : la réinitialisation passe par la passerelle, et redémarrer le serveur MCP
(`-RestartMcp`) ne remet plus rien à zéro.

Vérification automatique de la chaîne Teams → agent → serveur MCP → stockage, la veille :

```powershell
azd ai agent invoke onboarding-assistant --protocol invocations '{"task":"itsm_e2e"}'
```

Toutes les étapes doivent être `"ok": true` ; la sonde remet la démo à zéro en fin de parcours.

## 1. Les RH déclarent l'arrivée

Compte RH, conversation avec l'agent dans Teams :

1. Écrire `bonjour`, puis cliquer **Déclarer l'arrivée de Camille (démo)**. Variante en langage naturel :
   « Déclare l'arrivée de Jordan Martin le 5 janvier, service Comptabilité ».
2. Un aperçu s'affiche ; rien n'est créé avant **Déclarer cette arrivée**.
3. La frise apparaît avec les échéances : compte (J-7), matériel (J-5), logiciels (J-3), charte (J-1),
   remise du PC (jour J).

## 2. Le technicien prépare le poste

Compte technicien :

1. La notification « Nouvelle arrivée déclarée par les RH » arrive. Cliquer **Ouvrir le dossier**.
2. Valider **Création du compte** : cocher les contrôles, puis valider. Sans tous les contrôles, rien
   n'est enregistré.
3. Côté RH, la frise se met à jour. Le nouvel arrivant reçoit son premier message seulement maintenant :
   avant la création du compte, il n'a ni Teams ni poste.

## 3. Un retard, et les RH interviennent

1. Technicien : **Signaler un retard** sur « Préparation du matériel », motif « rupture », précision libre.
2. RH : l'alerte arrive, la frise passe en rouge.
3. RH : **Relancer le support**, modifier le message, **Envoyer la relance**. Le technicien est notifié ;
   aucune étape n'est modifiée.

## 4. Planifier avec Work IQ

1. RH : **Planifier l'accueil RH**. L'agent cherche des créneaux communs avec les droits délégués de la
   personne, affiche l'aperçu, puis **Envoyer l'invitation** crée l'événement Outlook.
2. Technicien : **Planifier la remise du PC**. Même principe ; le créneau est aussi proposé dans le
   dossier, jamais présenté comme confirmé tant que le nouvel arrivant n'a pas accepté.

Au premier usage, une carte **Autoriser** demande le consentement, puis **Réessayer**.

## 5. Rechercher dans Microsoft 365

RH ou technicien, question libre : « Où est la procédure MFA ? », « Cherche le modèle de lettre
d'accueil ». Work IQ répond avec ses sources (SharePoint, OneDrive, Outlook, Teams), limitées à ce que la
personne peut déjà lire.

En mode direct (`WORKIQ_MODE=direct`), ces questions passent par le modèle, qui choisit la fonction Work IQ :
« Trouve un créneau avec <adresse> mardi pour un point d'accueil » renvoie une carte de proposition ;
l'invitation n'est créée qu'après **Envoyer l'invitation**.

## 6. Le nouvel arrivant

1. Écrire `Mon premier jour` : avancement réel du dossier, prochaine étape, guide du jour J avec sources.
2. « Je n'arrive pas à ouvrir Outlook » : l'agent cherche d'abord dans la base documentaire, puis propose
   un brouillon de demande (catégorie, titre, description).
3. **Confirmer** : la référence n'apparaît qu'une fois la demande créée. Le technicien reçoit
   « Nouvelle demande ».
4. **Bloquer dans mon agenda** pour le rendez-vous de remise du PC (consentement Agenda au premier usage).

## 7. Microsoft 365 Copilot

Le même agent est disponible dans Copilot (m365.cloud.microsoft/chat, volet **Agents**). Les profils, les
données et les contrôles sont identiques ; les notifications push restent dans Teams.

Avec l'agent déclaratif facultatif (« Accueil POC – Tableau ») : « Affiche mon tableau d'onboarding ». Le
tableau interactif s'adapte au profil (frises et relance pour les RH, file et retards pour le technicien,
dossier et nouvelle demande pour le nouvel arrivant). Chaque action passe par un brouillon puis une
confirmation, et la notification correspondante arrive dans Teams. Teams et Copilot lisent et écrivent le même
ticketing, dans le serveur MCP : une étape cochée dans Teams apparaît aussitôt dans le tableau Copilot.

## Commandes utiles

| Commande | Profil | Effet |
| --- | --- | --- |
| `bonjour` | RH, technicien | Tableau de bord |
| `dossier` | technicien | Rouvre le dossier actif |
| `reset` | nouvel arrivant | Efface l'historique de conversation (le dossier est conservé) |
| `azd ai routine dispatch onboarding-sweep-demo` | poste de démo | Lance un balayage des échéances sans attendre |

## Répétition sans Azure

```powershell
python -m pytest -s -q tests/test_parcours_deux_profils.py
```

Le terminal déroule le parcours complet avec le bouchon et un modèle simulé.
