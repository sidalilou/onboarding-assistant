# Développement local

Tout fonctionne en local, sans ressource Azure ni Teams : le bouchon remplace
l'API de ticketing, et un modèle factice déterministe (`AGENT_MODEL_MODE=scripted`)
remplace le modèle Foundry en passant par les mêmes outils.

## Installation

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev,hosted,workiq]" -r mcp-server/requirements.txt
git config core.hooksPath .githooks
```

## Tests

```powershell
pytest
python tools/anonymization_guard.py --all
```

## Bouchon de l'API

```powershell
uvicorn mock_api.app:app --app-dir mock-api --port 8080
```

L'identité est simulée par l'en-tête `X-Dev-User` (`collaborateur`, `support`,
`autre-collaborateur`, `rh`) ou `X-User-Object-Id` (voir `mock-api/README.md`).

## Agent en console

Dans un second terminal (bouchon démarré) :

```powershell
$env:TICKETING_API_BASE_URL = "http://127.0.0.1:8080"
python -m agent.cli --user collaborateur
```

Exemples : « Où en est mon arrivée ? », « Quels sont les horaires de l'accueil ? »,
« Crée une demande : mon écran secondaire clignote », puis `/confirm`.

## Agent hébergé (conteneur, local)

`pip install -e ".[hosted]"` puis `python -m agent.hosting.server` (port 8088).
L'hôte `ActivityAgentServerHost` (`azure-ai-agentserver-activity` 1.0.0) expose
`POST /activity/messages` ; en local l'authentification est anonyme et le stockage
est `MemoryStorage` (`FoundryStorage` une fois hébergé). Test rapide sans canal :

```powershell
$body = '{"type":"message","id":"1","channelId":"msteams","serviceUrl":"http://localhost","deliveryMode":"expectReplies","from":{"id":"u1","aadObjectId":"11111111-1111-4111-8111-111111111111"},"recipient":{"id":"bot"},"conversation":{"id":"c1","conversationType":"personal"},"text":"Où en est mon arrivée ?"}'
Invoke-RestMethod -Method Post -Uri http://localhost:8088/activity/messages -ContentType application/json -Body $body
```

Pour un test de canal, utiliser Microsoft 365 Agents Playground. Si
`EXPECTED_TENANT_ID` est renseigné, les activités d'un autre tenant (ou sans tenant)
sont refusées. Le service `azure.ai.agent` est déclaré dans `azure.yaml` (racine).
Le déploiement est décrit dans [deploiement.md](deploiement.md).

## Cartes adaptatives

Les cartes sont chargées depuis `CARDS_DIR`, puis `m365/cards/`, puis
`src/agent/cards_fallback/` (cartes minimales de repli, même contrat).
