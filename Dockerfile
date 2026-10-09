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

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin kb \
    && mkdir -p /kb/user-guides /kb/images \
    && chown kb:kb /kb/images
USER kb
