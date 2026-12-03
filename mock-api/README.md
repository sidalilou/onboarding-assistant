# Bouchon de l'API de ticketing (POC)

FastAPI fidèle à `specs/ticketing-api.anonymized.openapi.json` (chemins, schémas,
codes 400/401/403/404/409/429), stockage en mémoire, données fictives.

```powershell
uvicorn mock_api.app:app --app-dir mock-api --port 8080
```

## Identité simulée (remplace localement l'auth Windows / la passerelle)

| En-tête | Valeur | Rôle |
|---|---|---|
| `X-Dev-User` | `collaborateur` | collaborateur, bénéficiaire de POC-10 |
| `X-Dev-User` | `support` | support (accès `support=true`, notes internes) |
| `X-Dev-User` | `autre-collaborateur` | autre collaborateur (propriétaire de POC-8), nouvel arrivant du pilote |
| `X-Dev-User` | `rh` | RH (déclare et suit les arrivées, propose la réunion de remise ; aucune étape technique) |
| `X-User-Object-Id` | aadObjectId fictif | en-tête provisoire de l'agent (ADR-002) |

## Comportements simulés

- CSRF : `GET /api/me` renvoie `csrfToken` et pose le cookie `poc-csrf` ; toute
  écriture exige l'en-tête correspondant (contrôle simplifié).
- Idempotence : `Idempotency-Key` (UUID) obligatoire sur `POST /api/tickets` ;
  rejeu identique → 200 `replayed=true` ; même clé, autre contenu → 409.
- Notes internes jamais renvoyées en vue collaborateur ; `internal=true` réservé au support.
- Données : POC-10 (arrivée, 2/5, créneau `proposed`), POC-9 (matériel), POC-8 (autre collaborateur).
- Endpoints support (`PATCH /api/tickets/{id}/tasks/{taskId}`) pour faire évoluer POC-10 dans les tests.
- Réunion de remise (extension proposée du contrat) : `POST /api/tickets/{id}/handover` (RH, support en repli)
  propose un créneau ; `POST /api/tickets/{id}/handover/response` (`accept`, `note`) : réponse du bénéficiaire,
  ou des RH pour lui avec `onBehalf=true` (accord obtenu par téléphone), tracée en commentaire public.
- Étapes dans l'ordre : compte, matériel, logiciels, remise du PC, charte (signée le jour de la remise).
