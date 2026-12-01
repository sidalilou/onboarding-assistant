# Serveur MCP passerelle ITSM (Azure Container Apps). Contexte de build : racine du dépôt.
#   az acr build -r <acr> -t onboarding-mcp:v1 -f mcp-server/Dockerfile .
# Image de base épinglée (version + empreinte) ; à mettre à jour avec les correctifs Debian/Python.
FROM python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/mock-api:/app/mcp-server:/app/src \
    PORT=8000

WORKDIR /app
COPY mcp-server/requirements.lock mcp-server/requirements.lock
RUN pip install --no-cache-dir --require-hashes --no-deps --only-binary=:all: -r mcp-server/requirements.lock

COPY mock-api/mock_api mock-api/mock_api
# Passerelle ITSM : vues Copilot partagées avec l'agent (modules légers, sans SDK Teams ni Foundry).
COPY src/agent/__init__.py src/agent/arrival_parser.py src/agent/labels.py src/agent/timeline.py src/agent/copilot_ops.py src/agent/
COPY mcp-server/onboarding_mcp mcp-server/onboarding_mcp

RUN useradd --uid 10001 --no-create-home appuser
USER 10001
EXPOSE 8000
CMD ["python", "-m", "onboarding_mcp.server"]
