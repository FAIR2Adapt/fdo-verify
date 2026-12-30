# Container step "verify"; build from the repository root: docker build -f integrations/lifewatch/Dockerfile -t fdo-verify .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /opt/fdo-verify

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY integrations/lifewatch/execute /usr/local/bin/execute
RUN pip install . && chmod +x /usr/local/bin/execute

# Reference bundle and profile are mounted.

ENTRYPOINT ["execute"]
