FROM python:3.13.18-alpine3.24@sha256:7984cf56ceaddebe4fefeb75d64000b9f45d8b77b11a09b24524da6cdc3af0c8
COPY --from=ghcr.io/astral-sh/uv:0.13.6@sha256:af22a52f5eafef3d78e551599d405c02df61919d18028f0cea8eda93bc9986d0 /uv /usr/local/bin/uv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_NO_CACHE=1
WORKDIR /app
COPY infra/docker/constraints.txt services/mcp/requirements.txt ./
RUN apk upgrade --no-cache \
 && apk add --no-cache 'busybox>=1.37.0-r32' 'libcrypto3>=3.5.10-r0' 'libssl3>=3.5.10-r0' \
 && uv pip uninstall --system pip \
 && rm -rf /usr/local/lib/python3.13/ensurepip \
 && uv pip install --no-cache --system -c constraints.txt -r requirements.txt \
 && uv pip check --system
COPY services/mcp/server.py ./
USER 10001:10001
CMD ["uvicorn", "server:create_app", "--factory", "--host", "0.0.0.0", "--port", "8765", "--no-access-log"]
