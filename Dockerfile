FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.10.12 /uv /uvx /bin/

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependency layer (cached until the lock changes)
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev --no-install-project

# Project source
COPY . .
RUN uv sync --locked --no-dev

# Build fails if the spaCy model is missing
RUN python -c "import spacy; spacy.load('en_core_web_lg')"

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin kb
USER kb

# The operator page. Inside the container it binds 0.0.0.0 so Docker can forward the port;
# docker-compose.yml publishes it on 127.0.0.1 of the machine only (decision 19).
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import os, socket; socket.create_connection(('127.0.0.1', int(os.environ.get('UI_PORT', '8000'))), 3).close()"
CMD ["python", "-m", "draft_service", "serve", "--host", "0.0.0.0"]
