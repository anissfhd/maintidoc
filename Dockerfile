# Image unique pour l'API, le serveur MCP et le bot : seule la commande change.
FROM ghcr.io/astral-sh/uv:0.9-python3.11-bookworm-slim AS build
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock .python-version README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src src
RUN uv sync --frozen --no-dev

FROM python:3.11-slim-bookworm
# libgl1 et libglib2.0-0 : nécessaires à l'OCR
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/* && useradd --uid 10001 --create-home maintidoc
WORKDIR /app
COPY --from=build --chown=maintidoc /app /app
COPY --chown=maintidoc scripts scripts
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
RUN mkdir -p data && chown maintidoc data
USER maintidoc
EXPOSE 8000 8765
CMD ["python", "-m", "maintidoc", "api"]
