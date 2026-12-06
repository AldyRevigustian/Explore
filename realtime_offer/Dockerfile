# syntax=docker/dockerfile:1
#
# Build (public PyPI):
#   docker build -t realtime-offer realtime_offer/
#
# Build with an internal index: put index-url / trusted-host in a pip.conf
# and pass it as a BuildKit secret. It is mounted only for the pip step and
# never stored in an image layer (a credential in --index-url or ARG is):
#   docker build --secret id=pipconf,src=./pip.conf -t realtime-offer realtime_offer/
#
# Base image is overridable, e.g. the internal registry:
#   docker build --build-arg BASE_IMAGE=<registry>/python:3.11-slim ...

ARG BASE_IMAGE=python:3.11-slim
FROM ${BASE_IMAGE}

ENV TZ=Asia/Jakarta \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_ENV=prod

WORKDIR /app

COPY requirements.txt .
RUN --mount=type=secret,id=pipconf,target=/etc/pip.conf,required=false \
    pip install --no-cache-dir -r requirements.txt

# Fail the build if the fast event loop / HTTP parser are missing.
RUN python -c "import uvloop, httptools, orjson; print('fast path OK')"

COPY src/ ./src/
COPY configs/ ./configs/

WORKDIR /app/src

EXPOSE 8050

# host, port, workers, backlog and keep-alive come from configs/api_conf.yaml
# (block chosen by APP_ENV). DB credentials come from PG_* env vars.
CMD ["python", "propensity_api.py"]
