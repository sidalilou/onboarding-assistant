# TEST — API ITSM fictive du faux « site » (bouchon mock-api, données fictives), jamais exposée sur Internet.
# Contexte de build préparé par tools/test-reseau-entreprise.ps1 (requirements-hosted.txt + mock-api/mock_api).
FROM python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements-hosted.txt ./
RUN pip install --no-cache-dir --require-hashes --no-deps --only-binary=:all: -r requirements-hosted.txt
COPY mock_api ./mock_api
RUN useradd --create-home --uid 10001 itsm
USER itsm
EXPOSE 8080
CMD ["python", "-m", "uvicorn", "mock_api.app:app", "--host", "0.0.0.0", "--port", "8080"]
