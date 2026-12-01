# ADR-002 : Identité de l'agent et droits de l'utilisateur

- **Statut** : proposé (à valider avec l'architecte du client)

## Contexte

L'API de ticketing dérive toujours l'identité de la session (authentification Windows + CSRF, pensée pour
un navigateur) et n'accepte jamais un utilisateur passé dans la requête. Elle n'a pas encore de lien avec
l'identité Teams/Entra. Un hosted agent publié dans Teams n'a **ni SSO ni passthrough du jeton utilisateur** :
aucun jeton délégué ne peut être transmis à l'API.

## Décision

1. **Identité utilisateur** = couple (`tenantId`, `aadObjectId`) lu dans l'Activity Teams, dont le JWT est validé
   avant les handlers. L'agent vérifie que `tenantId` est le tenant attendu.
2. L'identité n'est **jamais** fournie par le modèle, saisie par l'utilisateur ou lue dans les données d'une carte :
   elle est ajoutée côté serveur (`src/agent/identity.py`).
3. **Phase 1 (POC local, bouchon)** : en-tête **provisoire** `X-User-Object-Id` (déclaré dans
   `specs/agent-tools.openapi.json`) ; le bouchon accepte aussi `X-Dev-User` en développement.
4. **Phase 2 (APIM)** : l'agent appelle APIM avec son **identité d'agent Entra**. APIM valide le jeton
   (liste blanche `azp`/`appid`), supprime tout en-tête d'identité entrant et émet
   `X-Gateway-User-Oid`, `X-Gateway-Timestamp`, `X-Gateway-Request-Id`, `X-Gateway-Signature`
   (HMAC-SHA256, clé dans Key Vault). Le backend est appelé avec l'identité managée d'APIM (ADR-004).
5. L'API **mappe** l'`oid` → compte de ticketing et applique la vue **collaborateur**. **Sans correspondance,
   aucune création** : l'agent l'indique et oriente vers le support.
6. Aucun rôle technicien n'est attribué à l'identité de l'agent ; les opérations support et les champs
   `internal`/`support` sont refusés localement par l'agent, par APIM **et** par l'API.

## Conséquence

Il s'agit d'un modèle de **sous-système de confiance**, pas d'une délégation : l'API fait confiance à la
passerelle pour l'identité de l'utilisateur. La sécurité repose sur la validation du canal Teams, la
signature HMAC et l'impossibilité d'atteindre l'API autrement que par APIM.

## Repli

Si le client exige un appel **délégué** (OBO) jusqu'à l'API : M365 Agents SDK en Container Apps + Bot Service
propre avec connexion OAuth/SSO, et une API capable de valider un jeton Entra utilisateur. Handlers inchangés.

## Points ouverts

- Règle de correspondance Entra ↔ compte de ticketing (UPN, objectId, table de mapping).
- Nom définitif de l'en-tête de phase 1 (provisoire) et fenêtre anti-rejeu en phase 2.
