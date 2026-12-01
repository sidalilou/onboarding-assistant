# Modèle de menaces (STRIDE court) et gestion des secrets

Périmètre : utilisateur Teams → agent hébergé Foundry → (phase 2) APIM → API de ticketing sur site.
Actif principal : les demandes et données personnelles des collaborateurs ; capacité à agir au nom d'un utilisateur.

## STRIDE

| # | Catégorie | Menace | Atténuation | Statut |
| --- | --- | --- | --- | --- |
| S1 | Usurpation | Un appelant quelconque appelle APIM en se faisant passer pour l'agent | `validate-jwt` (émetteur Entra du tenant, audience dédiée) + liste blanche `azp`/`appid` de l'identité d'agent | Politique écrite |
| S2 | Usurpation | L'agent (ou un prompt injecté) choisit librement l'utilisateur au nom duquel il agit | L'`aadObjectId` provient de l'activité Teams authentifiée ; APIM le revalide (GUID), supprime les en-têtes d'identité entrants et ré-émet des en-têtes signés HMAC ; l'API ne fait confiance qu'à eux | Politique écrite ; validation côté API à implémenter (ADR-004) |
| S3 | Usurpation | Appel direct de l'API sur site en contournant APIM | Flux réseau limité au sous-réseau APIM ; jeton MI/mTLS exigé ; signature HMAC vérifiée | Dépend du Client |
| T1 | Altération | Ajout de champs non prévus (`internal`, `support`) pour escalader | Refus `400` si `support` en query ou `internal`/`support` dans le corps ; `validate-content` JSON ≤ 64 Kio | Politique écrite |
| T2 | Altération | Rejeu d'une requête signée | Horodatage + identifiant de requête signés ; fenêtre ≤ 5 min et cache anti-rejeu côté API ; `Idempotency-Key` sur la création | À implémenter côté API |
| R1 | Répudiation | Impossible d'attribuer une action | Corrélation W3C (`X-Gateway-Request-Id`), journaux APIM/App Insights avec oid pseudonyme, journaux API | Partiel |
| I1 | Divulgation | PII dans les journaux | Diagnostics APIM : aucun en-tête ni corps, IP client non journalisée, `search` masqué ; pas de prompt brut en télémétrie applicative | Configuré |
| I2 | Divulgation | Accès aux demandes d'autrui | Les 6 opérations « collaborateur » seulement ; périmètre appliqué par l'API selon l'oid signé | Contrat API |
| I3 | Divulgation | Fuite de secret dans le dépôt | Aucun secret versionné, `.env.example` sans valeur, garde d'anonymisation en pre-commit | En place |
| I4 | Divulgation | En-têtes techniques révélant la pile | Suppression `Server`, `X-Powered-By`, `X-AspNet-Version`, `Set-Cookie` en sortie | Politique écrite |
| D1 | Déni de service | Épuisement de l'API ou du quota modèle | `rate-limit-by-key` 100 appels/60 s par oid ; capacité modèle bornée (10 k TPM) ; timeout 30 s | Configuré |
| D2 | Déni de service | Coûts incontrôlés | Plafond d'ingestion Log Analytics 1 Go/j ; budgets Azure à définir par le Client | Partiel |
| E1 | Élévation | Exposition d'opérations d'administration de l'outil | APIM n'expose que 6 opérations ; toute autre route → 404 | Politique écrite |
| E2 | Élévation | Injection de prompt amenant l'agent à abuser de ses outils | Outils limités, confirmation utilisateur avant création/commentaire (côté delivery), aucune opération de support | À vérifier côté delivery |
| E3 | Élévation | RBAC trop large | Rôles minimaux : AcrPull (projet), Azure AI User, Key Vault Secrets User (APIM) ; clés locales Foundry désactivées ; admin ACR désactivé | Configuré |

## Gestion des secrets

- **Aucun secret dans le dépôt.** `infra/.env.example` ne contient que des noms de variables et des valeurs non
  sensibles ; les valeurs réelles proviennent de `azd env get-values` (fichier `.azure/<env>/.env`, ignoré par git).
- **Identités managées partout** : projet Foundry → ACR (AcrPull), identité d'agent → modèle (Azure AI User),
  APIM → Key Vault (Secrets User) et → API sur site (jeton Entra). `disableLocalAuth=true` sur Foundry, admin ACR
  désactivé.
- **Seul secret applicatif** : la clé HMAC passerelle → API. Générée hors dépôt
  (`[Convert]::ToBase64String((1..32 | % { Get-Random -Max 256 }) -as [byte[]])` ou équivalent cryptographique),
  passée via `APIM_GATEWAY_HMAC_KEY` (paramètre `@secure()`), stockée dans Key Vault, référencée par APIM en named
  value Key Vault ; partagée avec l'API sur site par un canal sécurisé. Rotation : nouvelle version Key Vault puis
  acceptation temporaire des deux clés côté API.
- **Chaîne App Insights** : non secrète au sens strict (ingestion seule) mais non versionnée.
- Key Vault : RBAC, purge protection, soft delete 7 j. Accès public conservé dans le POC (APIM y lit la clé) ;
  endpoint privé Key Vault à ajouter si l'isolation réseau est retenue (point ouvert).
