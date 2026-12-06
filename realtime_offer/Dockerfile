# syntax=docker/dockerfile:1
FROM registry.dti.co.id/kubedevgra_jarvisml-dev/api-jarvis-as-realtime-offer-issue:latest
# FROM registry.dti.co.id/ext_dtmc_ai/python:3.11-slim

ENV TZ=Asia/Jakarta

WORKDIR /app

# The package index (with its credentials) comes from a pip.conf passed as a
# build secret, so it never ends up in the Dockerfile or an image layer:
#   docker build --secret id=pipconf,src=./pip.conf -t <image> .
# pip.conf:
#   [global]
#   index-url = https://<user>:<password>@<artifactory host>/.../simple
#   trusted-host = <artifactory host>
COPY requirements.txt .
RUN --mount=type=secret,id=pipconf,target=/etc/pip.conf \
    pip install --no-cache-dir numpy==1.26.4 \
 && pip install --no-cache-dir -r requirements.txt

COPY src/ ./src/
COPY configs/ ./configs/

WORKDIR /app/src

EXPOSE 8050

# 2 workers: the pod limit is 1.5 CPU and one uvicorn process uses at most
# one core. Each worker has its own pool (pool_max_size in api_conf.yaml).
CMD ["uvicorn", "propensity_api:app", \
     "--host", "0.0.0.0", "--port", "8050", \
     "--workers", "2", \
     "--loop", "uvloop", \
     "--http", "httptools", \
     "--no-access-log", \
     "--backlog", "65535", \
     "--timeout-keep-alive", "30"]
