# Image du hosted agent (build distant ACR via `azd deploy`, docker.remoteBuild).
# Image de base épinglée (version + empreinte) ; à mettre à jour avec les correctifs Debian/Python.
FROM python:3.15.2-slim-trixie@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8088 \
    KNOWLEDGE_DIR=/app/knowledge \
    CARDS_DIR=/app/m365/cards \
    PYTHONPATH=/app/src:/app/mock-api

WORKDIR /app
# Dépendances verrouillées avec empreintes SHA-256 (requirements-hosted.txt, auditées par pip-audit).
COPY requirements-hosted.txt ./
RUN pip install --no-cache-dir --require-hashes --no-deps --only-binary=:all: -r requirements-hosted.txt
COPY src ./src
COPY knowledge ./knowledge
COPY m365/cards ./m365/cards
# Bouchon de ticketing (données fictives) embarqué pour la démo : actif seulement si EMBEDDED_MOCK_API=1.
COPY mock-api/mock_api ./mock-api/mock_api

RUN useradd --create-home --uid 10001 agent
USER agent
EXPOSE 8088
CMD ["python", "-m", "agent.hosting.server"]