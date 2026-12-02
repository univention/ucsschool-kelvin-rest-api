#!/usr/bin/env bats

# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

SCRIPT="$BATS_TEST_DIRNAME/../restore_data_after_setup"

setup() {
  export MOCK_CALLS="$BATS_TEST_TMPDIR/calls.log"
  : > "$MOCK_CALLS"
  ERROR_FILE="$BATS_TEST_TMPDIR/error-file"
  : > "$ERROR_FILE"

  mkdir "$BATS_TEST_TMPDIR/bin"
  mock flock MOCK_FLOCK_STATUS
  mock kelvin-sync-host-ucr MOCK_SYNC_STATUS
  export PATH="$BATS_TEST_TMPDIR/bin:$PATH"

  export KELVIN_UCR_BACKUP_DIR="$BATS_TEST_TMPDIR/backup"
  mkdir "$KELVIN_UCR_BACKUP_DIR"

  PROCESS_PID=""
  start_process kelvin
}

teardown() {
  kill "$PROCESS_PID" 2> /dev/null || true
}

# Puts $1 on PATH: it logs its call and exits with the status in $2 (default 0).
mock() {
  cat > "$BATS_TEST_TMPDIR/bin/$1" <<EOF
#!/bin/sh
echo $1 "\$@" >> "\$MOCK_CALLS"
exit "\${$2:-0}"
EOF
  chmod +x "$BATS_TEST_TMPDIR/bin/$1"
}

# Replaces the process the script under test treats as PID 1 with one that
# has $1 in its command line and records a SIGHUP in $HUP_FILE.
start_process() {
  [ -z "$PROCESS_PID" ] || kill "$PROCESS_PID"
  HUP_FILE="$BATS_TEST_TMPDIR/hup"
  local ready="$BATS_TEST_TMPDIR/ready-$1"
  python3 -c '
import pathlib, signal, sys, time
signal.signal(signal.SIGHUP, lambda *_: pathlib.Path(sys.argv[2]).touch())
pathlib.Path(sys.argv[3]).touch()
time.sleep(60)
' "$1" "$HUP_FILE" "$ready" > /dev/null 2>&1 3>&- &
  PROCESS_PID=$!
  export KELVIN_GUNICORN_PID="$PROCESS_PID"
  wait_for_file "$ready"
}

wait_for_file() {
  local i
  for i in $(seq 50); do
    [ -e "$1" ] && return 0
    sleep 0.1
  done
  return 1
}

assert_no_hup() {
  sleep 0.5
  [ ! -e "$HUP_FILE" ]
  kill -0 "$PROCESS_PID"
}

@test "restores each backup file under its lock, then syncs" {
  touch "$KELVIN_UCR_BACKUP_DIR/base.conf" "$KELVIN_UCR_BACKUP_DIR/base-forced.conf"

  run "$SCRIPT" --error-file "$ERROR_FILE"

  [ "$status" -eq 0 ]
  [ ! -s "$ERROR_FILE" ]
  grep -qx "flock /etc/univention/base.conf.lock mv -v $KELVIN_UCR_BACKUP_DIR/base.conf /etc/univention/base.conf" "$MOCK_CALLS"
  grep -qx "flock /etc/univention/base-forced.conf.lock mv -v $KELVIN_UCR_BACKUP_DIR/base-forced.conf /etc/univention/base-forced.conf" "$MOCK_CALLS"
  [ "$(wc -l < "$MOCK_CALLS")" -eq 3 ]
  [ "$(tail -n 1 "$MOCK_CALLS")" = "kelvin-sync-host-ucr" ]
}

@test "syncs without backup files" {
  run "$SCRIPT" --error-file "$ERROR_FILE"

  [ "$status" -eq 0 ]
  [ "$(cat "$MOCK_CALLS")" = "kelvin-sync-host-ucr" ]
}

@test "a failed restore is reported in the error file, and the sync still runs" {
  touch "$KELVIN_UCR_BACKUP_DIR/base.conf"
  export MOCK_FLOCK_STATUS=1

  run "$SCRIPT" --app ucsschool-kelvin-rest-api --error-file "$ERROR_FILE" --app-version 6.0.0

  [ "$status" -eq 1 ]
  [[ "$output" == "ERROR: Restoring base.conf of the previous container failed"*"The backup is $KELVIN_UCR_BACKUP_DIR/base.conf." ]]
  [ "$(cat "$ERROR_FILE")" = "${output#ERROR: }" ]
  grep -qx "kelvin-sync-host-ucr" "$MOCK_CALLS"
}

@test "a failed sync is reported in the error file, and gunicorn gets no SIGHUP" {
  start_process gunicorn
  export MOCK_SYNC_STATUS=1

  run "$SCRIPT" --error-file "$ERROR_FILE"

  [ "$status" -eq 1 ]
  [[ "$output" == "ERROR: Syncing the host UCR variables into the container failed"* ]]
  [ "$(cat "$ERROR_FILE")" = "${output#ERROR: }" ]
  assert_no_hup
}

@test "errors go to stderr only without an error file" {
  export MOCK_SYNC_STATUS=1

  run "$SCRIPT"

  [ "$status" -eq 1 ]
  [[ "$output" == "ERROR: Syncing the host UCR variables into the container failed"* ]]
}

@test "gunicorn as PID 1 gets a SIGHUP after the sync" {
  start_process gunicorn

  run "$SCRIPT" --error-file "$ERROR_FILE"

  [ "$status" -eq 0 ]
  wait_for_file "$HUP_FILE"
}

@test "another PID 1 gets no SIGHUP" {
  run "$SCRIPT" --error-file "$ERROR_FILE"

  [ "$status" -eq 0 ]
  assert_no_hup
}
