# ADR-004 : Authentification passerelle → API de ticketing sur site

- **Statut** : alternative (avec ADR-003). Phase POC : ADR-006, où le microservice MCP porte la crédential ITSM
  et reçoit l'identité utilisateur dans un en-tête signé par l'agent.
- **Contexte lié** : ADR-002 (identité), ADR-003 (APIM phase 2)

## Contexte

L'API de ticketing sur site utilise l'authentification Windows (Negotiate/Kerberos) et une protection CSRF
(en-tête `X-CSRF-TOKEN` + cookie). Ce schéma suppose un navigateur et un utilisateur du domaine. Or :

- APIM ne sait pas s'authentifier en Windows/Kerberos auprès d'un backend ;
- l'agent hébergé n'a pas de session navigateur ni de cookie CSRF ;
- l'utilisateur final est identifié par son `aadObjectId` Entra (activité Teams), pas par un ticket Kerberos.

Il faut donc un mode d'authentification **serveur à serveur** dédié au flux passerelle → API, et un moyen fiable de
transmettre l'identité de l'utilisateur.

## Décision proposée

1. **Authentification du client (APIM)**, au choix du Client :
   - **Option A (recommandée)** : jeton Entra obtenu par l'**identité managée d'APIM**
     (`authentication-managed-identity`, audience `api://poc-onb-ticketing-backend`). L'API valide émetteur, audience,
     signature et l'`oid`/`appid` de l'identité managée APIM (liste blanche).
   - **Option B** : **mTLS** — certificat client stocké dans Key Vault, présenté par APIM
     (`authentication-certificate`) ; l'API (IIS) vérifie l'empreinte/l'émetteur.
2. **Exemption CSRF** limitée à ce flux : l'API désactive la vérification CSRF **uniquement** pour les requêtes
   authentifiées par l'option A ou B (pas de cookie, donc pas de risque CSRF), et la conserve pour les navigateurs.
3. **Identité utilisateur** : APIM supprime tout en-tête d'identité entrant et émet
   `X-Gateway-User-Oid`, `X-Gateway-Timestamp`, `X-Gateway-Request-Id`, `X-Gateway-Signature`
   (`HMAC-SHA256(clé, "oid|ts|méthode|requestId")`, clé base64 ≥ 32 octets dans Key Vault). L'API :
   - vérifie la signature en temps constant ;
   - refuse un horodatage hors fenêtre de ±5 min et tout `requestId` déjà vu dans la fenêtre ;
   - fait correspondre l'`oid` à un collaborateur et applique son périmètre (seulement ses demandes).
4. **Surface** : seules les 6 opérations de `specs/agent-tools.openapi.json` sont routées ; `support` et `internal`
   sont refusés par APIM **et** par l'API (défense en profondeur).

## Alternatives écartées

| Alternative | Raison |
| --- | --- |
| Compte de service Windows + délégation Kerberos contrainte | Nécessite une passerelle sur le domaine ; APIM ne le supporte pas |
| On-Behalf-Of jusqu'à l'API | L'API ne consomme pas de jetons Entra utilisateur aujourd'hui ; jeton utilisateur dépendant du SSO Teams (à réévaluer si l'API devient « Entra-native ») |
| Transmettre l'oid en clair sans signature | Usurpation triviale si le réseau est atteint par un autre émetteur |
| Clé d'abonnement APIM seule | Secret partagé, pas d'identité de l'agent |

## Conséquences

- **Travail côté API (Client)** : validation de jeton Entra ou mTLS, exemption CSRF ciblée, vérification HMAC,
  cache anti-rejeu, journalisation de l'oid et du `requestId`.
- **Secret à gérer** : clé HMAC (Key Vault + canal de partage sécurisé avec l'équipe API, rotation à deux clés).
- **Alternative future** : si l'API accepte un jeton utilisateur Entra (OBO), la signature HMAC peut être retirée.
- Les en-têtes `X-Gateway-*` deviennent un contrat : à documenter dans ADR-002 (format de l'identité transmise).
