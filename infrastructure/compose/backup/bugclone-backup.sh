#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# BugClone production-grade backup profile for the Compose stack (compose.backup.yaml; Master §19.7
# "RPO <= 15 min for configured production-grade backup profile", NFR-19, FT-22).
#
#   bugclone-backup.sh loop             back up now, then every BUGCLONE_BACKUP_INTERVAL_SECONDS
#   bugclone-backup.sh once             one backup
#   bugclone-backup.sh check            exit 0 when the newest backup is younger than 2 intervals + 5 min
#   bugclone-backup.sh list             backups, newest last
#   bugclone-backup.sh restore [NAME]   restore NAME (default: the newest) into an EMPTY database and home
#
# One backup is a directory /backups/<UTC stamp>/ with
#   bugclone-db.dump   pg_dump --format=custom of the metadata database (one consistent snapshot)
#   bugclone-home.tar  the home volume without the plaintext token and transient directories
#   BACKUP             key=value facts: format, snapshot_started_utc (every transaction committed
#                      before it is in the dump), finished_utc, server version
#   SHA256SUMS         sha256 of the three files above
# A backup is written to <stamp>.partial and renamed when complete, so a crash never leaves a
# half-written backup that looks complete; LATEST names the newest complete backup.
#
# Runs in the stack's own postgres image, so pg_dump/pg_restore have the server's major version.
# Configuration (environment): PGHOST, PGPORT, PGUSER, PGDATABASE, PGPASSWORD (never on argv),
# BUGCLONE_BACKUP_DIR (/backups), BUGCLONE_BACKUP_HOME (/data), BUGCLONE_BACKUP_INTERVAL_SECONDS
# (300; 60..86400), BUGCLONE_BACKUP_KEEP (288 = one day at 5 minutes; >= 1).
# The RPO of this profile is at most one interval plus the duration of one backup.
set -eu

FORMAT="bugclone.compose-backup.v1"
DIR="${BUGCLONE_BACKUP_DIR:-/backups}"
HOME_DIR="${BUGCLONE_BACKUP_HOME:-/data}"
INTERVAL="${BUGCLONE_BACKUP_INTERVAL_SECONDS:-300}"
KEEP="${BUGCLONE_BACKUP_KEEP:-288}"
DB_FILE="bugclone-db.dump"
HOME_FILE="bugclone-home.tar"

log() { printf '%s bugclone-backup %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2; }
die() { log "error: $*"; exit 1; }

is_uint() { case "$1" in '' | *[!0-9]*) return 1 ;; *) return 0 ;; esac; }

validate() {
  is_uint "$INTERVAL" || die "BUGCLONE_BACKUP_INTERVAL_SECONDS must be a whole number of seconds"
  [ "$INTERVAL" -ge 60 ] && [ "$INTERVAL" -le 86400 ] || die "BUGCLONE_BACKUP_INTERVAL_SECONDS must be 60..86400"
  is_uint "$KEEP" && [ "$KEEP" -ge 1 ] || die "BUGCLONE_BACKUP_KEEP must be a whole number >= 1"
  [ -d "$DIR" ] || die "backup directory $DIR does not exist"
}

# Complete backups, oldest first (names are UTC stamps, so they sort by time).
complete_backups() {
  for entry in "$DIR"/[0-9]*Z; do
    [ -f "$entry/SHA256SUMS" ] && basename "$entry"
  done | sort
}

prune() {
  total=$(complete_backups | wc -l)
  excess=$((total - KEEP))
  if [ "$excess" -gt 0 ]; then
    complete_backups | head -n "$excess" | while read -r old; do
      rm -rf "${DIR:?}/$old"
      log "pruned $old"
    done
  fi
}

once() {
  validate
  for stale in "$DIR"/*.partial; do
    [ -e "$stale" ] && rm -rf "$stale"
  done
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  work="$DIR/$stamp.partial"
  umask 077
  mkdir "$work"
  started=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  pg_dump --format=custom --no-password --file "$work/$DB_FILE"
  server=$(psql --no-password --tuples-only --no-align --command "show server_version")
  tar -C "$HOME_DIR" --exclude=./token --exclude=./tmp --exclude=./locks --exclude=./sandboxes \
    -cf "$work/$HOME_FILE" .
  finished=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  {
    echo "format=$FORMAT"
    echo "snapshot_started_utc=$started"
    echo "finished_utc=$finished"
    echo "server_version=$server"
    echo "interval_seconds=$INTERVAL"
    echo "home_owner=$(stat -c %u:%g "$HOME_DIR")"
    echo "home_mode=$(stat -c %a "$HOME_DIR")"
  } > "$work/BACKUP"
  (cd "$work" && sha256sum "$DB_FILE" "$HOME_FILE" BACKUP > SHA256SUMS)
  mv "$work" "$DIR/$stamp"
  printf '%s\n' "$stamp" > "$DIR/LATEST.tmp"
  mv "$DIR/LATEST.tmp" "$DIR/LATEST"
  log "backup $stamp complete (snapshot $started, finished $finished)"
  prune
}

loop() {
  validate
  log "backing up every ${INTERVAL}s, keeping $KEEP backups"
  next=$(date -u +%s)
  while :; do
    if ! (once); then
      log "backup failed; retrying at the next interval"
    fi
    next=$((next + INTERVAL))
    now=$(date -u +%s)
    while [ "$next" -le "$now" ]; do next=$((next + INTERVAL)); done
    sleep $((next - now))
  done
}

check() {
  [ -f "$DIR/LATEST" ] || die "no backup yet"
  latest=$(cat "$DIR/LATEST")
  [ -f "$DIR/$latest/SHA256SUMS" ] || die "LATEST names an incomplete backup"
  age=$(($(date -u +%s) - $(date -u -r "$DIR/$latest/SHA256SUMS" +%s)))
  limit=$((2 * INTERVAL + 300))
  [ "$age" -le "$limit" ] || die "newest backup $latest is ${age}s old (limit ${limit}s)"
  echo "ok $latest ${age}s"
}

restore() {
  name="${1:-}"
  if [ -z "$name" ] || [ "$name" = "latest" ]; then
    [ -f "$DIR/LATEST" ] || die "no backup to restore"
    name=$(cat "$DIR/LATEST")
  fi
  case "$name" in *[!0-9TZ]* | '') die "backup names are UTC stamps such as 20261222T101500Z" ;; esac
  src="$DIR/$name"
  [ -f "$src/SHA256SUMS" ] || die "backup $name is not complete"
  (cd "$src" && sha256sum -c SHA256SUMS >/dev/null) || die "backup $name does not match its SHA256SUMS"
  grep -qx "format=$FORMAT" "$src/BACKUP" || die "backup $name has an unknown format"
  tables=$(psql --no-password --tuples-only --no-align \
    --command "select count(*) from pg_tables where schemaname = 'public'")
  [ "$tables" = "0" ] || die "the target database is not empty; restore only into an empty database"
  if [ -n "$(ls -A "$HOME_DIR" 2>/dev/null | grep -v '^lost+found$' || true)" ]; then
    die "the target home is not empty; restore only into an empty home volume"
  fi
  log "restoring $name"
  pg_restore --no-password --no-owner --exit-on-error --dbname "$PGDATABASE" "$src/$DB_FILE"
  tar -C "$HOME_DIR" -xpf "$src/$HOME_FILE"
  # A fresh volume's root belongs to root: give it back the home's owner and mode (the API user).
  owner=$(sed -n 's/^home_owner=//p' "$src/BACKUP")
  mode=$(sed -n 's/^home_mode=//p' "$src/BACKUP")
  if [ "$(id -u)" = "0" ] && [ -n "$owner" ]; then
    chown "$owner" "$HOME_DIR" || die "could not give the restored home its owner $owner"
    [ -n "$mode" ] && chmod "$mode" "$HOME_DIR"
  fi
  log "restored $name ($(grep '^snapshot_started_utc=' "$src/BACKUP"))"
  echo "restored $name"
}

case "${1:-}" in
  loop) loop ;;
  once) once ;;
  check) check ;;
  list) complete_backups ;;
  restore) shift; restore "${1:-}" ;;
  *) die "usage: bugclone-backup.sh loop|once|check|list|restore [NAME]" ;;
esac
