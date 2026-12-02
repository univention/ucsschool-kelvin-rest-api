#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only
#
# ENV VARS:
#
#   TRUSTED_PROXY_IPS: Optional. Comma-separated IPs/CIDRs trusted for
#   X-Forwarded-* headers. If unset, Gunicorn ignores forwarded headers.

TIMEOUT="${APPCENTER_WAIT_TIMEOUT:-60}"
elapsed=0
while [[ ! -f "/etc/machine.secret" ]]; do
    if [[ $elapsed -ge $TIMEOUT ]]; then
        echo "ERROR: timed out waiting for /etc/machine.secret after ${TIMEOUT}s" >&2
        exit 1
    fi
    echo "waiting for /etc/machine.secret (${elapsed}s / ${TIMEOUT}s)" >&2
    sleep 1
    ((elapsed++))
done

kelvin-sync-host-ucr || exit 1

if [[ -z "${UCSSCHOOL_KELVIN_DB_URI}" ]]; then
    DB_URI_FILE="${UCSSCHOOL_KELVIN_DB_URI_FILE:-/etc/ucsschool/kelvin/postgresql-kelvin.uri}"
    TIMEOUT="${MIGRATE_WAIT_TIMEOUT:-120}"
    elapsed=0
    while [[ ! -f "$DB_URI_FILE" ]]; do
        if [[ $elapsed -ge $TIMEOUT ]]; then
            echo "ERROR: timed out waiting for $DB_URI_FILE after ${TIMEOUT}s" >&2
            exit 1
        fi
        echo "waiting for $DB_URI_FILE (${elapsed}s / ${TIMEOUT}s)" >&2
        sleep 1
        ((elapsed++))
    done
fi

read -r skip_migration <<< "${SKIP_UCSSCHOOL_KELVIN_DB_MIGRATION-false}"
case "${skip_migration,,}" in
    false | no | 0 | off)
        echo "Migration log:" >&2
        alembic --config pyproject.toml upgrade head
        echo "... migration done" >&2
        ;;
    *)
        echo "WARNING: Skipped the Kelvin DB migration, because SKIP_UCSSCHOOL_KELVIN_DB_MIGRATION is '$SKIP_UCSSCHOOL_KELVIN_DB_MIGRATION'." >&2
        ;;
esac

NUM_WORKERS="${NUM_WORKERS:-$(ucr get ucsschool/kelvin/processes)}"

if [[ -z "$NUM_WORKERS" ]]; then
    NUM_WORKERS="2"
elif [[ "$NUM_WORKERS" -lt  "1" ]]; then
    NUM_WORKERS="$(nproc)"
fi

python -c "import openapi_client_udm"

if [[ $? -eq 1 ]]; then
    echo "Module openapi_client_udm is not installed. Installing..." >&2
    MACHINE_USER="$(hostname)\$"
    MACHINE_PASSWORD=$(cat /etc/machine.secret)
    UPDATE_LOCKFILE="/tmp/update_openapi_client_lock"
    /usr/bin/flock "$UPDATE_LOCKFILE" \
        update_openapi_client \
        --generator java \
        --jar /kelvin/openapi-generator/jar/openapi-generator-cli-*.jar \
        --username "$MACHINE_USER" \
        --password "$MACHINE_PASSWORD" \
        "$DOCKER_HOST_NAME"
fi

exec gunicorn \
    --workers "$NUM_WORKERS" \
    --worker-class uvicorn.workers.UvicornWorker \
    ${TRUSTED_PROXY_IPS:+--forwarded-allow-ips="$TRUSTED_PROXY_IPS"} \
    --bind 0.0.0.0:8911 \
    ucsschool.kelvin.main:app
