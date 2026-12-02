# SPDX-FileCopyrightText: 2020-2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

FROM gitregistry.knut.univention.de/univention/dev/projects/ucs-base-image/ucs-base-python-527:0.24.5@sha256:b2211f931bb03d2c86550b6671b1c43dc5dde8ad075cafc2220f8f55851d54d8 AS base

ARG OPENAPI_CLIENT_GENERATOR_VERSION="5.4.0"
ARG OPENAPI_CLIENT_GENERATOR_JAR="openapi-generator-cli-$OPENAPI_CLIENT_GENERATOR_VERSION.jar"
ARG OPENAPI_CLIENT_GENERATOR_JAR_URL="https://repo1.maven.org/maven2/org/openapitools/openapi-generator-cli/$OPENAPI_CLIENT_GENERATOR_VERSION/$OPENAPI_CLIENT_GENERATOR_JAR"

ENV PYTHONUNBUFFERED=1
ENV VIRTUAL_ENV="/venv"

ADD $OPENAPI_CLIENT_GENERATOR_JAR_URL /kelvin/openapi-generator/jar/

WORKDIR /kelvin

FROM base AS builder

ENV UV_SYSTEM_PYTHON=1
ENV UV_PROJECT_ENVIRONMENT="/venv"
ENV UV_VERSION=0.10.10
ENV PIPX_BIN_DIR="/usr/local/bin"
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    git \
    libldap2-dev \
    libsasl2-dev \
    pipx \
    python3-dev \
    xz-utils
RUN pipx install uv=="$UV_VERSION"

COPY uv.lock .
COPY pyproject.toml .
COPY kelvin-api ./kelvin-api
COPY ucs-school-import ./ucs-school-import
COPY ucs-school-lib ./ucs-school-lib
COPY univention-directory-manager-modules-slim ./univention-directory-manager-modules-slim
COPY univention-lib-slim ./univention-lib-slim
COPY ucsschool-objects ./ucsschool-objects
COPY kelvin-connector ./kelvin-connector
COPY openapi-client-udm-1.0.2.tar.gz .
COPY ucs-test-ucsschool-kelvin ./ucs-test-ucsschool-kelvin

ARG KELVIN_BUILD_VERSION="999.0.0"
# Installs the test groups, as the CI unit tests and the in-container integration tests
# run in this image: univention/dev/education/ucsschool-kelvin-rest-api#298
RUN KELVIN_BUILD_VERSION=$KELVIN_BUILD_VERSION uv sync --locked --all-packages --no-dev --group test
RUN cd ucs-test-ucsschool-kelvin && apt-get build-dep -y . && dpkg-buildpackage


# Render readme.rst and changelog.rst into the static HTML served by the API.
# Reuses the documentation image so the Univention Sphinx roles resolve without
# mirroring the doc toolchain into this project (build_docs.py explains why).
FROM gitregistry.knut.univention.de/univention/dev/docs/sphinx-docker/base@sha256:5d6aac4c1f8d7af49db226d07984f01c3f6c0e99e78d671942a9ffd32cb60639 AS docs-builder
WORKDIR /kelvin
RUN pip install --no-cache-dir lxml
COPY build_docs.py .
COPY kelvin-api/changelog.rst kelvin-api/readme.rst ./kelvin-api/
RUN python3 build_docs.py


FROM base AS kelvin-prod

RUN apt-get update && apt-get install -y --no-install-recommends libldap-2.5-0 libmagic1 openjdk-17-jre-headless procps
RUN mkdir -pv /etc/univention/kelvin
RUN mkdir -pv /var/lib/ucs-school-import/kelvin-hooks
RUN mkdir -pv /var/lib/ucs-school-lib/kelvin-hooks
RUN mkdir -pv /var/cache/univention-config/
COPY --from=builder $VIRTUAL_ENV $VIRTUAL_ENV
COPY --from=builder /kelvin/ucs-test-ucsschool-kelvin*deb ./
COPY uv.lock .
COPY pyproject.toml .
COPY docker/start-kelvin.sh .
COPY kelvin-api ./kelvin-api
COPY --from=docs-builder /kelvin/kelvin-api/static/changelog.html /kelvin/kelvin-api/static/readme.html ./kelvin-api/static/
COPY alembic ./alembic
COPY pyproject.toml .
COPY ucs-school-import ./ucs-school-import
COPY ucs-school-lib ./ucs-school-lib
COPY univention-directory-manager-modules-slim ./univention-directory-manager-modules-slim
COPY univention-lib-slim ./univention-lib-slim
COPY ucsschool-objects ./ucsschool-objects
COPY kelvin-connector ./kelvin-connector
COPY openapi-client-udm-1.0.2.tar.gz .
COPY ucs-school-import/usr/share/ucs-school-import/configs/ /usr/share/ucs-school-import/configs/
COPY ucs-school-import/modules/ucsschool/lib/create_ou.py ucs-school-lib/modules/ucsschool/lib/create_ou.py
COPY kelvin-api/usr/share/ucs-school-import/checks/*.py /usr/share/ucs-school-import/checks/
COPY kelvin-api/empty_configs /var/lib/ucs-school-import/configs
COPY kelvin-api/usr/share/ucs-school-import/configs/kelvin_defaults.json /usr/share/ucs-school-import/configs/

ENV PATH="$VIRTUAL_ENV/bin:$PATH"
HEALTHCHECK --interval=5s --timeout=3s --start-period=60s --retries=5 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://localhost:8911/health')" || exit 1
ENTRYPOINT ["/kelvin/start-kelvin.sh"]
EXPOSE 8911

ARG app_id
ARG commit
ARG date
ARG version

LABEL "description"="Image of UCS app 'UCS@school Kelvin REST API' ('$app_id')." \
    "url"="https://www.univention.com/products/univention-app-center/app-catalog/$app_id/" \
    "version"="$version" \
    "release date"="$date" \
    "commit"="$commit" \
    "APP_NAME"="ucsschool-kelvin-rest-api"


FROM gitregistry.knut.univention.de/univention/dev/projects/ucs-base-image/ucs-base-python-527:0.24.5@sha256:b2211f931bb03d2c86550b6671b1c43dc5dde8ad075cafc2220f8f55851d54d8 AS connector-builder

WORKDIR /app

ENV UV_SYSTEM_PYTHON=1
ENV UV_PROJECT_ENVIRONMENT="/venv"
ENV UV_VERSION=0.10.10
ENV PIPX_BIN_DIR="/usr/local/bin"

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    git \
    libldap2-dev \
    libsasl2-dev \
    pipx \
    python3-dev \
    xz-utils
RUN pipx install uv=="$UV_VERSION"

COPY uv.lock .
COPY pyproject.toml .
COPY kelvin-api ./kelvin-api
COPY ucs-school-import ./ucs-school-import
COPY ucs-school-lib ./ucs-school-lib
COPY univention-directory-manager-modules-slim ./univention-directory-manager-modules-slim
COPY univention-lib-slim ./univention-lib-slim
COPY openapi-client-udm-1.0.2.tar.gz .
COPY ucsschool-objects ./ucsschool-objects
COPY kelvin-connector ./kelvin-connector
COPY ucs-test-ucsschool-kelvin ./ucs-test-ucsschool-kelvin

# The connector's CI unit tests run in this image: univention/dev/education/ucsschool-kelvin-rest-api#298
RUN uv --directory ./kelvin-connector sync --locked --no-dev --group test

FROM gitregistry.knut.univention.de/univention/dev/projects/ucs-base-image/ucs-base-python-527:0.24.5@sha256:b2211f931bb03d2c86550b6671b1c43dc5dde8ad075cafc2220f8f55851d54d8 AS connector-prod
ENV PYTHONUNBUFFERED=1
ENV VIRTUAL_ENV="/venv"
ENV PATH="$VIRTUAL_ENV/bin:$PATH"

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends libldap-2.5-0 && rm -rf /var/lib/apt/lists/*
COPY --from=connector-builder $VIRTUAL_ENV $VIRTUAL_ENV
COPY docker/start-connector.sh .
COPY alembic ./alembic
COPY kelvin-connector ./kelvin-connector
COPY ucsschool-objects ./ucsschool-objects

ENTRYPOINT ["/app/start-connector.sh"]
VOLUME /var/log
VOLUME /etc/univention

ARG app_id
ARG commit
ARG date
ARG version
