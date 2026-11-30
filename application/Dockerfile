# Build context is the application/ directory.   docker build -t job-api:dev application
# BASE_IMAGE lets the build pull through a registry mirror (D21).
# Pinned by digest (multi-arch index), so every build starts from the same base.
ARG BASE_IMAGE=python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
FROM ${BASE_IMAGE} AS build
WORKDIR /src
COPY pyproject.toml requirements.lock ./
COPY src ./src
# requirements.lock holds the exact versions. pyproject.toml keeps the ranges.
RUN pip install --no-cache-dir --prefix=/install -c requirements.lock ".[api]"

FROM ${BASE_IMAGE}
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
# Use a fixed numeric UID. Kubernetes can then check runAsNonRoot.
RUN useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin app
COPY --from=build /install /usr/local
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["python", "-m", "jobapi"]
