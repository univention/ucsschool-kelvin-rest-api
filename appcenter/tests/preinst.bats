#!/usr/bin/env bats

# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

setup() {
  # Mock bin directory placed in front of PATH
  export MOCK_BIN="appcenter/tests/mocks"
  export PATH="$MOCK_BIN:$PATH"

  # Temporary log for mocked command calls
  export MOCK_CALLS="$BATS_TEST_TMPDIR/calls.log"
  : > "$MOCK_CALLS"

  # Simple store file for mocked UCR params key
  export MOCK_UCR_STORE="$BATS_TEST_TMPDIR/ucr_params.store"
  : > "$MOCK_UCR_STORE"

  export DOCKER_BIP_KEY="docker/daemon/default/opts/bip"
  export DOCKER_PARAMS_KEY="appcenter/apps/ucsschool-kelvin-rest-api/docker/params"

  # The provisioning-version check imports univention.appcenter.app.LooseVersion,
  # which only exists on a UCS docker host. Put a faithful stub on PYTHONPATH.
  export PYTHONPATH="$BATS_TEST_DIRNAME/stubs${PYTHONPATH:+:$PYTHONPATH}"

  # Controls what the mocked `univention-ldapsearch` emits (default: nothing).
  export MOCK_LDAP_OUTPUT=""

  # Source the script under test without executing side effects
  # BATS_TEST_DIRNAME points to this test file's directory
  source "$BATS_TEST_DIRNAME/../preinst"
}

# Emit an LDIF-ish block as `univention-ldapsearch -LLL ... univentionAppVersion`
# would for the given provisioning-service versions (one arg per installed
# server object).
ldap_output_for_versions() {
  local out="" v
  for v in "$@"; do
    out+="univentionAppVersion: ${v}"$'\n'
  done
  printf '%s' "$out"
}

@test "set_kelvin_docker_env_trusted_proxy_ips sets when params empty" {
  # pre conditions
  ucr set "$DOCKER_BIP_KEY=172.17.0.1/16"

  # call the SUT
  run set_kelvin_docker_env_trusted_proxy_ips
  [ "$status" -eq 0 ]

  # Verify the value was set as expected
  STORE_VAL=$(ucr get $DOCKER_PARAMS_KEY)
  [ "$STORE_VAL" = "--env TRUSTED_PROXY_IPS=172.17.0.1" ]

  # Verify calls were made to ucr get (param + bip) and ucr set
  grep -q "^ucr get appcenter/apps/ucsschool-kelvin-rest-api/docker/params$" "$MOCK_CALLS"
  grep -q "^ucr get docker/daemon/default/opts/bip$" "$MOCK_CALLS"
  grep -q "^ucr set appcenter/apps/ucsschool-kelvin-rest-api/docker/params=--env TRUSTED_PROXY_IPS=172.17.0.1$" "$MOCK_CALLS"
}

@test "set_kelvin_docker_env_trusted_proxy_ips appends when other params exist" {
  # pre conditions
  ucr set "$DOCKER_BIP_KEY=10.0.0.1/24"
  ucr set "$DOCKER_PARAMS_KEY=\"--env FOO=bar\""

  # call the SUT
  run set_kelvin_docker_env_trusted_proxy_ips
  [ "$status" -eq 0 ]

  # Existing params + space + new env
  STORE_VAL=$(ucr get $DOCKER_PARAMS_KEY)
  [ "$STORE_VAL" = "--env FOO=bar --env TRUSTED_PROXY_IPS=10.0.0.1" ]

  grep -q "^ucr set appcenter/apps/ucsschool-kelvin-rest-api/docker/params=--env FOO=bar --env TRUSTED_PROXY_IPS=10.0.0.1$" "$MOCK_CALLS"
}

@test "set_kelvin_docker_env_trusted_proxy_ips is idempotent when already present" {
  # pre conditions
  ucr set "$DOCKER_BIP_KEY=10.0.0.1/24"
  ucr set "$DOCKER_PARAMS_KEY=\"--env TRUSTED_PROXY_IPS=1.2.3.4\""

  # Clear previous call log
  : > "$MOCK_CALLS"

  # call the SUT
  run set_kelvin_docker_env_trusted_proxy_ips
  [ "$status" -eq 0 ]

  # No change expected
  STORE_VAL=$(ucr get $DOCKER_PARAMS_KEY)
  [ "$STORE_VAL" = "--env TRUSTED_PROXY_IPS=1.2.3.4" ]

  # Ensure no `ucr set` call occurred
  if grep -q "^ucr set " "$MOCK_CALLS"; then
    echo "Unexpected ucr set call found" >&2
    false
  fi
}

@test "check_provisioning_service_version: not installed -> returns 1" {
  export MOCK_LDAP_OUTPUT=""

  run check_provisioning_service_version
  [ "$status" -eq 1 ]

  # The domain-installed check must use the exact appcenter LDAP filter.
  grep -q "univentionObjectType=appcenter/app" "$MOCK_CALLS"
  grep -q "univentionAppID=provisioning-service_\*" "$MOCK_CALLS"
  grep -q "univentionAppInstalledOnServer=\*" "$MOCK_CALLS"
}

@test "check_provisioning_service_version: exactly the minimum -> returns 0" {
  export MOCK_LDAP_OUTPUT="$(ldap_output_for_versions 2.2)"

  run check_provisioning_service_version
  [ "$status" -eq 0 ]
}

@test "check_provisioning_service_version: only an older version -> returns 2" {
  export MOCK_LDAP_OUTPUT="$(ldap_output_for_versions 2.1)"

  run check_provisioning_service_version
  [ "$status" -eq 2 ]
}

@test "check_provisioning_service_version: 2.10 beats 2.2 (numeric, not lexical) -> returns 0" {
  export MOCK_LDAP_OUTPUT="$(ldap_output_for_versions 2.10)"

  run check_provisioning_service_version
  [ "$status" -eq 0 ]
}

@test "check_provisioning_service_version: newer major -> returns 0" {
  export MOCK_LDAP_OUTPUT="$(ldap_output_for_versions 3.0)"

  run check_provisioning_service_version
  [ "$status" -eq 0 ]
}

@test "check_provisioning_service_version: several servers, one recent enough -> returns 0" {
  export MOCK_LDAP_OUTPUT="$(ldap_output_for_versions 2.1 2.3)"

  run check_provisioning_service_version
  [ "$status" -eq 0 ]
}

@test "check_provisioning_service_version: several servers, all too old -> returns 2" {
  export MOCK_LDAP_OUTPUT="$(ldap_output_for_versions 2.0 2.1)"

  run check_provisioning_service_version
  [ "$status" -eq 2 ]
}

@test "check_provisioning_service_version: honours an explicit minimum argument" {
  export MOCK_LDAP_OUTPUT="$(ldap_output_for_versions 2.5)"

  run check_provisioning_service_version 3.0
  [ "$status" -eq 2 ]

  run check_provisioning_service_version 2.4
  [ "$status" -eq 0 ]
}

@test "check_provisioning_service_version: default minimum is 2.2" {
  [ "$MIN_PROVISIONING_VERSION" = "2.2" ]
}

create_host_ucr_files() {
  export HOST_UCR_DIR="$BATS_TEST_TMPDIR/univention"
  mkdir -p "$HOST_UCR_DIR"
  local name
  for name in $HOST_UCR_FILES; do
    : > "$HOST_UCR_DIR/$name"
  done
}

@test "missing_host_ucr_files: prints nothing when all files exist" {
  create_host_ucr_files

  run missing_host_ucr_files
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

@test "missing_host_ucr_files: prints missing files and directories" {
  create_host_ucr_files
  rm "$HOST_UCR_DIR/base-ldap.conf" "$HOST_UCR_DIR/base-schedule.conf"
  mkdir "$HOST_UCR_DIR/base-schedule.conf"

  run missing_host_ucr_files
  [ "$status" -eq 0 ]
  [ "$output" = "$HOST_UCR_DIR/base-ldap.conf"$'\n'"$HOST_UCR_DIR/base-schedule.conf" ]
}

@test "missing_host_ucr_files: checks the five base*.conf files" {
  [ "$HOST_UCR_DIR" = "/etc/univention" ]
  [ "$HOST_UCR_FILES" = "base.conf base-defaults.conf base-forced.conf base-ldap.conf base-schedule.conf" ]
}

@test "main: aborts when a host UCR file is missing" {
  create_host_ucr_files
  rm "$HOST_UCR_DIR/base-forced.conf"
  local errorfile="$BATS_TEST_TMPDIR/error"

  run main --error-file "$errorfile"
  [ "$status" -eq 1 ]
  [ "$(cat "$errorfile")" = "The application 'UCS@school Kelvin REST API' requires these UCR files on the host: $HOST_UCR_DIR/base-forced.conf. Remove any directory at these paths, run 'ucr dump' to recreate the files, and try again." ]
  ! grep -q "univentionAppVersion" "$MOCK_CALLS"
}

create_container_ucr_files() {
  export MOCK_CONTAINER="kelvin-container"
  export MOCK_CONTAINER_UCR_DIR="$BATS_TEST_TMPDIR/container-univention"
  mkdir -p "$MOCK_CONTAINER_UCR_DIR"
  local name
  for name in $HOST_UCR_FILES; do
    : > "$MOCK_CONTAINER_UCR_DIR/$name"
  done
  ucr set "$CONTAINER_KEY=$MOCK_CONTAINER"
}

# write_ucr_layer <dir> <file> <key: value>...
write_ucr_layer() {
  local dir="$1" name="$2"
  shift 2
  {
    echo "# univention_ $name"
    echo
    printf '%s\n' "$@"
  } > "$dir/$name"
}

@test "host_ucr_sync_overwrites: prints container values that differ from the host" {
  create_host_ucr_files
  create_container_ucr_files
  write_ucr_layer "$HOST_UCR_DIR" base.conf \
    "ucsschool/import/a: host" "users/default/b: same" "mail/hosteddomains: example.com"
  write_ucr_layer "$MOCK_CONTAINER_UCR_DIR" base.conf \
    "ucsschool/import/a: container" "users/default/b: same" "mail/hosteddomains: example.org" \
    "ucsschool/ldap/c: only in container"

  run host_ucr_sync_overwrites "$MOCK_CONTAINER_UCR_DIR"
  [ "$status" -eq 0 ]
  [ "$output" = "mail/hosteddomains: 'example.org' -> 'example.com'"$'\n'"ucsschool/import/a: 'container' -> 'host'"$'\n'"ucsschool/ldap/c: 'only in container' -> (unset)" ]
}

@test "host_ucr_sync_overwrites: compares with the effective host value" {
  create_host_ucr_files
  create_container_ucr_files
  write_ucr_layer "$HOST_UCR_DIR" base.conf "ucsschool/import/a: normal"
  write_ucr_layer "$HOST_UCR_DIR" base-forced.conf "ucsschool/import/a: forced"
  write_ucr_layer "$HOST_UCR_DIR" base-defaults.conf "ucsschool/import/b: default"
  write_ucr_layer "$MOCK_CONTAINER_UCR_DIR" base.conf "ucsschool/import/a: forced" "ucsschool/import/b: default"

  run host_ucr_sync_overwrites "$MOCK_CONTAINER_UCR_DIR"
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

@test "host_ucr_sync_overwrites: ignores values the sync doesn't change" {
  create_host_ucr_files
  create_container_ucr_files
  write_ucr_layer "$HOST_UCR_DIR" base.conf "ucsschool/import/shadowed: host" "ucsschool/import/host-only: host"
  write_ucr_layer "$MOCK_CONTAINER_UCR_DIR" base.conf \
    "ucsschool/import/empty: " "ucsschool/import/shadowed: container" "ucsschool/kelvin/log_level: DEBUG" \
    "ldap/server/name: synced key" "server/role: memberserver"
  write_ucr_layer "$MOCK_CONTAINER_UCR_DIR" base-forced.conf "ucsschool/import/shadowed: forced"
  write_ucr_layer "$MOCK_CONTAINER_UCR_DIR" base-defaults.conf "ucsschool/import/default: container default"

  run host_ucr_sync_overwrites "$MOCK_CONTAINER_UCR_DIR"
  [ "$status" -eq 0 ]
  [ "$output" = "ldap/server/name: 'synced key' -> (unset)" ]
}

@test "host_ucr_sync_overwrites: evaluates the templated defaults of the host" {
  create_host_ucr_files
  create_container_ucr_files
  write_ucr_layer "$HOST_UCR_DIR" base.conf "ucsschool/import/base: value"
  write_ucr_layer "$HOST_UCR_DIR" base-defaults.conf "ucsschool/import/templated: @%@ucsschool/import/base@%@"
  write_ucr_layer "$MOCK_CONTAINER_UCR_DIR" base.conf "ucsschool/import/templated: value"

  run host_ucr_sync_overwrites "$MOCK_CONTAINER_UCR_DIR"
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

@test "host_ucr_sync_overwrites: prints empty values that turn a variable with a true default off" {
  create_host_ucr_files
  create_container_ucr_files
  write_ucr_layer "$MOCK_CONTAINER_UCR_DIR" base.conf "ucsschool/validation/username/windows-check: "

  run host_ucr_sync_overwrites "$MOCK_CONTAINER_UCR_DIR"
  [ "$status" -eq 0 ]
  [ "$output" = "ucsschool/validation/username/windows-check: '' -> (unset)" ]

  write_ucr_layer "$HOST_UCR_DIR" base.conf "ucsschool/validation/username/windows-check: "
  run host_ucr_sync_overwrites "$MOCK_CONTAINER_UCR_DIR"
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

@test "host_ucr_sync_overwrites: knows the variables read with a true default" {
  [ "$HOST_UCR_EMPTY_IS_FALSE_KEYS" = "ucsschool/validation/username/windows-check" ]
}

@test "host_ucr_sync_overwrites: fails on unreadable files" {
  create_host_ucr_files
  create_container_ucr_files
  printf 'ucsschool/import/a: \xff\n' > "$MOCK_CONTAINER_UCR_DIR/base.conf"

  run host_ucr_sync_overwrites "$MOCK_CONTAINER_UCR_DIR"
  [ "$status" -ne 0 ]
}

@test "host_ucr_sync_overwrites: knows the synced variables" {
  [ "$HOST_UCR_SYNCED_PREFIXES" = "groups/default/ ucsschool/import/ ucsschool/ldap/ ucsschool/validation/ users/default/" ]
  [ "$HOST_UCR_SYNCED_KEYS" = "dhcpd/ldap/base ldap/server/name ldap/server/port mail/hosteddomains ucsschool/default/share/nfs ucsschool/local/oulist ucsschool/singlemaster ucsschool/username/max_length" ]
}

@test "check_host_ucr_sync: returns 1 and prints the overwrites on an upgrade from 5" {
  create_host_ucr_files
  create_container_ucr_files
  write_ucr_layer "$MOCK_CONTAINER_UCR_DIR" base.conf "ucsschool/import/a: container"
  rm "$MOCK_CONTAINER_UCR_DIR/base-schedule.conf"

  run check_host_ucr_sync 5.1.0
  [ "$status" -eq 1 ]
  [ "$output" = "ucsschool/import/a: 'container' -> (unset)" ]
  grep -q "^docker cp kelvin-container:/etc/univention/base.conf " "$MOCK_CALLS"
}

@test "check_host_ucr_sync: returns 0 if nothing would change" {
  create_host_ucr_files
  create_container_ucr_files

  run check_host_ucr_sync 5.1.0
  [ "$status" -eq 0 ]
  [ -z "$output" ]
}

@test "check_host_ucr_sync: skips upgrades from versions with the sync, and installations" {
  create_host_ucr_files
  create_container_ucr_files
  write_ucr_layer "$MOCK_CONTAINER_UCR_DIR" base.conf "ucsschool/import/a: container"

  local version
  for version in 6.0.0 6.1.0 10.0.0 ""; do
    run check_host_ucr_sync "$version"
    [ "$status" -eq 0 ]
  done
  run grep -q "^docker " "$MOCK_CALLS"
  [ "$status" -eq 1 ]
}

@test "check_host_ucr_sync: is skipped if the overwrites are accepted" {
  create_host_ucr_files
  create_container_ucr_files
  write_ucr_layer "$MOCK_CONTAINER_UCR_DIR" base.conf "ucsschool/import/a: container"

  local value
  for value in yes True 1 enabled; do
    ucr set "$HOST_UCR_SYNC_ACCEPT_KEY=$value"
    run check_host_ucr_sync 5.1.0
    [ "$status" -eq 0 ]
    [ "$output" = "Not checking the UCR variables of the container, because $HOST_UCR_SYNC_ACCEPT_KEY is '$value'." ]
  done

  ucr set "$HOST_UCR_SYNC_ACCEPT_KEY=no"
  run check_host_ucr_sync 5.1.0
  [ "$status" -eq 1 ]
}

@test "check_host_ucr_sync: is skipped if the container doesn't exist" {
  create_host_ucr_files
  create_container_ucr_files
  ucr set "$CONTAINER_KEY=gone"

  run check_host_ucr_sync 5.1.0
  [ "$status" -eq 0 ]
  [ "$output" = "Not checking the UCR variables of the container, because the container doesn't exist." ]
}

@test "check_host_ucr_sync: returns 2 if base.conf of the container can't be read" {
  create_host_ucr_files
  create_container_ucr_files
  rm "$MOCK_CONTAINER_UCR_DIR/base.conf"

  run check_host_ucr_sync 5.1.0
  [ "$status" -eq 2 ]
}

@test "check_host_ucr_sync: returns 2 without copying if no temporary directory can be created" {
  create_host_ucr_files
  create_container_ucr_files
  mktemp() { return 1; }

  run check_host_ucr_sync 5.1.0
  [ "$status" -eq 2 ]
  run grep -q "^docker cp " "$MOCK_CALLS"
  [ "$status" -eq 1 ]
}

@test "check_host_ucr_sync: returns 2 if the UCR files of the container can't be parsed" {
  create_host_ucr_files
  create_container_ucr_files
  printf 'ucsschool/import/a: \xff\n' > "$MOCK_CONTAINER_UCR_DIR/base.conf"

  run check_host_ucr_sync 5.1.0
  [ "$status" -eq 2 ]
}

@test "main: aborts an upgrade that would overwrite values in the container" {
  create_host_ucr_files
  create_container_ucr_files
  write_ucr_layer "$MOCK_CONTAINER_UCR_DIR" base.conf "ucsschool/username/max_length: 15"
  local errorfile="$BATS_TEST_TMPDIR/error"

  run main --error-file "$errorfile" --old-version 5.1.0
  [ "$status" -eq 1 ]
  [ "$(cat "$errorfile")" = "The upgrade would overwrite these UCR variables in the container of the application 'UCS@school Kelvin REST API' with the values of the host:
ucsschool/username/max_length: '15' -> (unset)
See https://docs.software-univention.de/ucsschool-kelvin-rest-api/installation-configuration.html#upgrade-to-6" ]
  run grep -q "univentionAppVersion" "$MOCK_CALLS"
  [ "$status" -eq 1 ]
}

@test "main: aborts an upgrade if the UCR files of the container can't be read" {
  create_host_ucr_files
  create_container_ucr_files
  rm "$MOCK_CONTAINER_UCR_DIR/base.conf"
  local errorfile="$BATS_TEST_TMPDIR/error"

  run main --error-file "$errorfile" --old-version 5.1.0
  [ "$status" -eq 1 ]
  [ "$(cat "$errorfile")" = "The UCR variables in the container of the application 'UCS@school Kelvin REST API' couldn't be read to check which values the upgrade would overwrite. See https://docs.software-univention.de/ucsschool-kelvin-rest-api/installation-configuration.html#upgrade-to-6" ]
}

@test "create_connector_env_file creates an empty private env file" {
  export CONNECTOR_ENV_FILE="$BATS_TEST_TMPDIR/conf/provisioning/connector.env"

  run create_connector_env_file
  [ "$status" -eq 0 ]

  [ -f "$CONNECTOR_ENV_FILE" ]
  [ ! -s "$CONNECTOR_ENV_FILE" ]
  [ "$(stat -c %a "$CONNECTOR_ENV_FILE")" = "600" ]
}

@test "create_connector_env_file keeps an existing env file" {
  export CONNECTOR_ENV_FILE="$BATS_TEST_TMPDIR/connector.env"
  echo "PROVISIONING_PASSWORD=kept" > "$CONNECTOR_ENV_FILE"

  run create_connector_env_file
  [ "$status" -eq 0 ]

  [ "$(cat "$CONNECTOR_ENV_FILE")" = "PROVISIONING_PASSWORD=kept" ]
}
