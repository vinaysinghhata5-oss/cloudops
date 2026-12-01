# syntax=docker/dockerfile:1.7
FROM python:3.12-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /src
RUN python -m venv /venv
COPY pyproject.toml ./
COPY src ./src
RUN /venv/bin/pip install .

FROM python:3.12-slim
ARG APP_VERSION=dev
LABEL org.opencontainers.image.title="cloudops" org.opencontainers.image.version="${APP_VERSION}"
# Non-root, numeric UID (Pod Security "restricted"); HOME is an emptyDir at runtime
# because the root filesystem is read-only and the Agent SDK keeps state in ~/.claude.
# Patch base-image packages Trivy flags as fixable HIGH/CRITICAL (pinned, so builds are reproducible).
RUN apt-get update \
 && apt-get install -y --no-install-recommends libzstd1=1.5.7+dfsg-1+deb13u1 \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --create-home --home-dir /home/app app
COPY --from=build /venv /venv
ENV PATH=/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/home/app APP_VERSION=${APP_VERSION}
USER 10001
ENTRYPOINT ["python", "-m", "cloudops"]
