# Serveur MCP passerelle ITSM (Azure Container Apps). Contexte de build : racine du dépôt.
#   az acr build -r <acr> -t onboarding-mcp:v1 -f mcp-server/Dockerfile .
# Image de base épinglée (version + empreinte) ; à mettre à jour avec les correctifs Debian/Python.
FROM python:3.15.2-slim-trixie@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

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
