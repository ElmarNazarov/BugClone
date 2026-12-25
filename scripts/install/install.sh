#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# BugClone quick install from the released, signed images (no source checkout, no image build).
#
#   curl -fsSLO https://raw.githubusercontent.com/ElmarNazarov/BugClone/main/scripts/install/install.sh
#   sh install.sh                       # read it first; it never pipes anything into a shell
#
# Steps:
#   1. downloads infrastructure/compose/compose.release.yaml at the release tag v<version>, or from main when
#      the file at the tag does not pin <version> (the pins are committed after the release), or from --ref;
#   2. checks that every BugClone image in it is ghcr.io/elmarnazarov/bugclone/<name>:<version>@sha256:<digest>
#      and that it runs no other image than the pinned PostgreSQL; then keeps it in --dir;
#   3. verifies each image keylessly with cosign when cosign is installed: the signature must come from the
#      release workflow of the tag (https://github.com/ElmarNazarov/BugClone/.github/workflows/release.yml@refs/tags/v<version>,
#      issuer https://token.actions.githubusercontent.com), as verify-release.py does. Without cosign it
#      warns and goes on; --require-signatures makes that an error;
#   4. pulls the sandbox images the worker starts (runner, browser-runner, media-tools, fault-proxy) by
#      digest, unless --no-sandbox-images;
#   5. docker compose up -d --wait, then mints a personal operator token inside the API container
#      (operator_token.py over loopback) into {BUGCLONE_HOME}/token with mode 0600. The token is never
#      printed; a token file that already works against the stack is kept;
#   6. checks the API (/readyz and /api/v1/me with the token), the Web UI and the MCP endpoint and prints
#      the endpoints.
#
# Options (environment variable in brackets):
#   --version X.Y.Z        release to install [BUGCLONE_VERSION] (default: 1.0.0)
#   --ref REF              Git ref (tag, branch or commit) to download the compose file from
#                          (default: tag vX.Y.Z, then main, whichever pins X.Y.Z first)
#   --compose-file PATH    use a local copy of compose.release.yaml instead of downloading it
#   --dir DIR              where the compose file is kept [BUGCLONE_INSTALL_DIR] (default: {BUGCLONE_HOME}/release)
#   --project-name NAME    compose project [BUGCLONE_STACK_PROJECT] (default: bugclone)
#   --require-signatures   fail when cosign is missing or a signature does not verify
#   --no-sandbox-images    do not pre-pull the sandbox images (browser demos then report the image missing)
#   --no-start             download and verify only
#   -h, --help
# {BUGCLONE_HOME} defaults to ~/.bugclone. BUGCLONE_API_PORT, BUGCLONE_WEB_PORT and BUGCLONE_MCP_PORT
# choose the loopback ports (default 7460, 7461, 7462).
#
# Exit status: 0 installed (or verified with --no-start), 1 a step failed, 2 blocked (a prerequisite is missing).

set -eu

REPO="ElmarNazarov/BugClone"
REGISTRY="ghcr.io/elmarnazarov/bugclone"
REGISTRY_RE="ghcr\.io/elmarnazarov/bugclone"
COMPOSE_PATH="infrastructure/compose/compose.release.yaml"
ISSUER="https://token.actions.githubusercontent.com"
PRODUCT_IMAGES="api worker web mcp runner browser-runner media-tools fault-proxy engine"
SANDBOX_IMAGES="runner browser-runner media-tools fault-proxy"

VERSION="${BUGCLONE_VERSION:-1.0.0}"
REF=""
COMPOSE_SRC=""
HOME_DIR="${BUGCLONE_HOME:-$HOME/.bugclone}"
DIR="${BUGCLONE_INSTALL_DIR:-}"
PROJECT="${BUGCLONE_STACK_PROJECT:-bugclone}"
REQUIRE_SIGNATURES=0
SANDBOX=1
START=1

say() { printf '%s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
blocked() { printf 'BLOCKED: %s\n' "$*" >&2; exit 2; }
need_arg() { [ "$#" -ge 2 ] && [ -n "$2" ] || fail "$1 needs a value"; }
usage() { sed -n '/^# Options/,/^# Exit status/p' "$0" | sed 's/^# \{0,1\}//'; }

while [ "$#" -gt 0 ]; do
  case "$1" in
    --version) need_arg "$@"; VERSION="$2"; shift 2 ;;
    --ref) need_arg "$@"; REF="$2"; shift 2 ;;
    --compose-file) need_arg "$@"; COMPOSE_SRC="$2"; shift 2 ;;
    --dir) need_arg "$@"; DIR="$2"; shift 2 ;;
    --project-name) need_arg "$@"; PROJECT="$2"; shift 2 ;;
    --require-signatures) REQUIRE_SIGNATURES=1; shift ;;
    --no-sandbox-images) SANDBOX=0; shift ;;
    --no-start) START=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) fail "unknown option: $1 (see --help)" ;;
  esac
done

printf '%s\n' "$VERSION" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$' || fail "--version must look like 1.2.3, got: $VERSION"
printf '%s\n' "$PROJECT" | grep -Eq '^[a-z0-9][a-z0-9_-]*$' || fail "--project-name must be lowercase letters, digits, - or _"
[ -n "$REF" ] && { printf '%s\n' "$REF" | grep -Eq '^[A-Za-z0-9._/-]+$' || fail "--ref contains unexpected characters"; }
[ -n "$DIR" ] || DIR="$HOME_DIR/release"
TAG="v$VERSION"
IDENTITY="https://github.com/$REPO/.github/workflows/release.yml@refs/tags/$TAG"

# ------------------------------------------------------------------------------ prerequisites
command -v docker >/dev/null 2>&1 || blocked "docker not found: install Docker Desktop 4.30+ or Docker Engine 24+ with Compose v2.24+"
docker compose version >/dev/null 2>&1 || blocked "the Docker Compose v2 plugin is missing (docker compose version)"
docker info >/dev/null 2>&1 || blocked "the Docker daemon is not reachable (is Docker running? docker info)"
command -v curl >/dev/null 2>&1 || blocked "curl not found"

# ------------------------------------------------------------------------------ 1-2. compose file and pins
mkdir -p "$DIR"
COMPOSE="$DIR/compose.yaml"
TMP="$DIR/compose.yaml.download"
trap 'rm -f "$TMP"' EXIT INT TERM

fetch() { # fetch REF -> 0 downloaded, 1 not found at that ref, 2 other failure
  url="https://raw.githubusercontent.com/$REPO/$1/$COMPOSE_PATH"
  code=$(curl -sS -L --proto '=https' --tlsv1.2 -o "$TMP" -w '%{http_code}' "$url") || return 2
  case "$code" in
    200) SOURCE="$url"; return 0 ;;
    404) return 1 ;;
    *) warn "$url answered HTTP $code"; return 2 ;;
  esac
}

check_pins() { # check_pins -> 0 when $TMP pins every BugClone image to $VERSION by digest (sets REFS); 1 otherwise
  REFS=""
  PROBLEM=""
  for name in $PRODUCT_IMAGES; do
    found=$(grep -Eo "$REGISTRY_RE/$name:[^[:space:]\"']+" "$TMP" | sort -u)
    if [ -z "$found" ]; then PROBLEM="it does not pin $REGISTRY/$name"; return 1; fi
    if [ "$(printf '%s\n' "$found" | wc -l | tr -d ' ')" -ne 1 ]; then PROBLEM="it pins $REGISTRY/$name more than once"; return 1; fi
    if ! printf '%s\n' "$found" | grep -Eq "^$REGISTRY_RE/$name:$VERSION@sha256:[0-9a-f]{64}$"; then
      PROBLEM="$found is not $REGISTRY/$name:$VERSION@sha256:<digest>"; return 1
    fi
    REFS="$REFS $found"
  done
  other=$(grep -E '^[[:space:]]*image:' "$TMP" | grep -Ev "image: \*[a-z-]+-image$|image: postgres:[0-9.]+-alpine@sha256:[0-9a-f]{64}$" || true)
  if [ -n "$other" ]; then PROBLEM="it runs an image that is neither a pinned BugClone image nor the pinned PostgreSQL: $other"; return 1; fi
  return 0
}

if [ -n "$COMPOSE_SRC" ]; then
  [ -f "$COMPOSE_SRC" ] || fail "--compose-file $COMPOSE_SRC does not exist"
  cp "$COMPOSE_SRC" "$TMP"
  SOURCE="$COMPOSE_SRC"
  check_pins || fail "$SOURCE: $PROBLEM"
elif [ -n "$REF" ]; then
  fetch "$REF" || fail "could not download $COMPOSE_PATH at $REF"
  check_pins || fail "$SOURCE: $PROBLEM"
else
  # The pins of X.Y.Z are committed after vX.Y.Z is published, so the tag may predate them: then main.
  ok=0
  for candidate in "$TAG" main; do
    set +e; fetch "$candidate"; rc=$?; set -e
    if [ "$rc" -eq 0 ] && check_pins; then ok=1; break; fi
    [ "$rc" -eq 2 ] && fail "could not download $COMPOSE_PATH at $candidate"
    if [ "$rc" -eq 0 ]; then say "note: $COMPOSE_PATH at $candidate does not pin $VERSION ($PROBLEM)"; else say "note: $COMPOSE_PATH does not exist at $candidate"; fi
  done
  [ "$ok" -eq 1 ] || fail "no compose file pinning $VERSION at $TAG or main; pass --ref with a commit that pins it"
fi
say "compose file: $SOURCE"
say "OK: every BugClone image is pinned to $VERSION by digest"

# ------------------------------------------------------------------------------ 3. signatures
if command -v cosign >/dev/null 2>&1; then
  for ref in $REFS; do
    if cosign verify --certificate-identity "$IDENTITY" --certificate-oidc-issuer "$ISSUER" "$ref" >/dev/null 2>&1; then
      say "OK: signature of $ref"
    else
      fail "the signature of $ref does not verify for $IDENTITY"
    fi
  done
elif [ "$REQUIRE_SIGNATURES" -eq 1 ]; then
  blocked "cosign not found (https://docs.sigstore.dev/cosign/system_config/installation/); --require-signatures needs it"
else
  warn "cosign not found: image signatures NOT verified (install cosign, or pass --require-signatures to insist)"
fi

mv "$TMP" "$COMPOSE"

if [ "$START" -eq 0 ]; then
  say "compose file verified: $COMPOSE (--no-start)"
  exit 0
fi

# ------------------------------------------------------------------------------ 4. sandbox images
if [ "$SANDBOX" -eq 1 ]; then
  for name in $SANDBOX_IMAGES; do
    for ref in $REFS; do
      case "$ref" in
        "$REGISTRY/$name:"*) say "pulling $ref"; docker pull -q "$ref" >/dev/null || fail "docker pull $ref failed" ;;
      esac
    done
  done
fi

# ------------------------------------------------------------------------------ 5. start, token
if [ -z "${BUGCLONE_DOCKER_GID:-}" ] && [ "$(uname -s)" = "Linux" ] && [ -z "${DOCKER_HOST:-}" ] && [ -S /var/run/docker.sock ]; then
  BUGCLONE_DOCKER_GID=$(stat -c %g /var/run/docker.sock)
  export BUGCLONE_DOCKER_GID
fi

dc() { docker compose --project-name "$PROJECT" --file "$COMPOSE" "$@"; }

say "starting the stack (project $PROJECT); the first start pulls the images"
dc up --detach --wait --wait-timeout 600 --quiet-pull || { dc ps >&2 || true; fail "docker compose up --wait failed; see: docker compose -p $PROJECT -f $COMPOSE logs"; }

port_of() { # port_of SERVICE PORT -> host:port published on loopback
  out=$(dc port "$1" "$2" | head -n 1)
  [ -n "$out" ] || fail "$1 publishes no port"
  printf '127.0.0.1:%s\n' "${out##*:}"
}
API="http://$(port_of api 7460)"
WEB="http://$(port_of web 7461)"
MCP="http://$(port_of mcp 7462)/mcp"

answered() { [ "$1" -ge 200 ] 2>/dev/null && [ "$1" -lt 500 ]; } # an HTTP answer below 500 (000: no answer)
status_of() { curl -s -o /dev/null -w '%{http_code}' "$@" || true; }
with_token() { # with_token URL -> HTTP status of the URL with the token header (passed on stdin, not argv)
  printf 'Authorization: Bearer %s\n' "$(cat "$TOKEN_FILE")" | curl -s -o /dev/null -w '%{http_code}' -H @- "$1" || true
}

i=0
until [ "$(status_of "$API/readyz")" = "200" ]; do
  i=$((i + 1)); [ "$i" -le 60 ] || fail "$API/readyz did not report ready"; sleep 2
done

TOKEN_FILE="$HOME_DIR/token"
mkdir -p "$HOME_DIR"
if [ -s "$TOKEN_FILE" ] && [ "$(with_token "$API/api/v1/me")" = "200" ]; then
  say "token: $TOKEN_FILE already works with this stack (kept)"
else
  NEW="$TOKEN_FILE.new"
  (
    umask 077
    dc exec -T api sh -c 'python /usr/local/lib/bugclone/operator_token.py --name quick-install | python -c "import json, sys; print(json.load(sys.stdin)[\"token\"])"' > "$NEW"
  ) || { rm -f "$NEW"; fail "minting the operator token failed"; }
  [ -s "$NEW" ] || { rm -f "$NEW"; fail "operator_token.py returned no token"; }
  chmod 600 "$NEW"
  mv "$NEW" "$TOKEN_FILE"
  say "token: minted a personal operator token into $TOKEN_FILE (mode 0600, not printed)"
fi

# ------------------------------------------------------------------------------ 6. checks
code=$(with_token "$API/api/v1/me"); [ "$code" = "200" ] || fail "GET $API/api/v1/me with the token answered $code"
code=$(status_of "$WEB/"); answered "$code" || fail "the Web UI $WEB/ answered $code"
code=$(status_of "$MCP"); answered "$code" || fail "the MCP endpoint $MCP answered $code"

cat <<EOF

BugClone $VERSION is running (compose project $PROJECT).
  API     $API      (GET $API/readyz)
  Web UI  $WEB      (sign in with the token)
  MCP     $MCP
  Token   $TOKEN_FILE   (personal operator token, mode 0600; never printed)

Compose file: $COMPOSE
  status   docker compose -p $PROJECT -f $COMPOSE ps
  logs     docker compose -p $PROJECT -f $COMPOSE logs
  stop     docker compose -p $PROJECT -f $COMPOSE down             (--volumes also deletes the data)
Demo and CLI: docs/getting-started.md "Install from the released images".
EOF
