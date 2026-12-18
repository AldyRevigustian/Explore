# Markdown -> styled PDF generator (docgen)
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    DOCGEN_FONTS_DIR=/opt/docgen/fonts \
    HOME=/tmp

# Graphviz lays out the diagrams; curl fetches the fonts.
RUN apt-get update \
 && apt-get install -y --no-install-recommends graphviz curl ca-certificates fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/docgen
COPY requirements.txt .
# Python deps + the Chromium build that matches the pinned Playwright version.
RUN pip install -r requirements.txt \
 && playwright install --with-deps chromium \
 && chmod -R a+rX "$PLAYWRIGHT_BROWSERS_PATH" \
 && rm -rf /var/lib/apt/lists/*

# Fonts (SIL OFL): pinned versions, verified by SHA-256.
COPY scripts/fetch-fonts.sh scripts/
RUN sh scripts/fetch-fonts.sh "$DOCGEN_FONTS_DIR"

COPY docgen ./docgen
ENV PYTHONPATH=/opt/docgen

# The repository is mounted here by docker-compose.
WORKDIR /work
ENTRYPOINT ["python", "-m", "docgen"]
CMD ["--config", "pdf-generator/techdoc.toml"]
