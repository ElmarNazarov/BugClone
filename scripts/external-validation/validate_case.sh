#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# External validation of one case: use BugClone as an external user would, through the public CLI and REST
# API only, against a running local stack (`just up`). Usage:
#
#   scripts/external-validation/validate_case.sh CASE_DIR OUT_DIR
#
# CASE_DIR (see README.md) names a public repository and commit of another project, onboarding files, a
# synthetic defect patch, a bug report and a human-written test plan. The script clones the project into
# OUT_DIR/work, commits the onboarding (base), the defect (bugged) and its revert (fixed) on a throwaway local
# branch, and then: registers the bugged commit, files the case, analyzes it, submits the plan, runs the
# reproduction, exports and verifies the capsule, replays it offline from a checkout of the bugged commit and
# verifies the fixed commit against it. Every approval is printed with its scope before the operator token
# decides it (POST /approvals/{id}/decide, docs/api.md); this is the operator's decision for this run, like
# `just demo --yes`. Every step is recorded in OUT_DIR/steps.tsv and OUT_DIR/*.json; a failed step is recorded
# and the script stops at the first step whose result the next one needs.
set -uo pipefail

CASE_DIR="$(cd "$1" && pwd)"
OUT="$(mkdir -p "$2" && cd "$2" && pwd)"
CASE="$(basename "$CASE_DIR")"
API="${BUGCLONE_API_URL:-http://127.0.0.1:7460}"
HOME_DIR="${BUGCLONE_HOME:-$HOME/.bugclone}"
BC=(uv run --no-sync bugclone)
WORK="$OUT/work"
mkdir -p "$WORK"
: > "$OUT/steps.tsv"
# shellcheck disable=SC1091
source "$CASE_DIR/case.env"

AUTH_HEADER="$WORK/auth.header"
umask 077
printf 'Authorization: Bearer %s\n' "$(cat "$HOME_DIR/token")" > "$AUTH_HEADER"
umask 022

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*" | tee -a "$OUT/log.txt" >&2; }
record() { printf '%s\t%s\t%s\n' "$1" "$2" "$3" >> "$OUT/steps.tsv"; }
stop() { log "STOP at $1: $2"; record "$1" "stopped" "$2"; summary; exit 1; }

# bc NAME ARGS...: run the bugclone CLI with --json; stdout to NAME.json, stderr to NAME.err; returns the exit code.
bc() {
  local name="$1"; shift
  printf '$ bugclone %s\n' "$*" >> "$OUT/commands.log"
  "${BC[@]}" --json "$@" > "$OUT/$name.json" 2> "$OUT/$name.err"
  local code=$?
  record "$name" "$code" "bugclone $*"
  log "$name: exit $code"
  return "$code"
}

api() { curl -sS --fail-with-body -H @"$AUTH_HEADER" -H 'Content-Type: application/json' "$API/api/v1$1" "${@:2}"; }

# approve ID: print the approval scope, then approve exactly that scope hash with the operator token.
approve() {
  local id="$1" file="$OUT/approval-$1.json"
  api "/approvals/$id" > "$file" || { log "cannot read approval $id"; return 1; }
  log "approval $id: $(jq -c '{approval_type, status, action: .scope.action, expected_effect: .scope.expected_effect,
    materials: .scope.materials, destinations: .scope.destinations, scope_hash}' "$file")"
  [ "$(jq -r .status "$file")" = "PENDING" ] || return 0
  jq -n --arg h "$(jq -r .scope_hash "$file")" \
    '{decision: "approve", reviewed_scope_hash: $h, comment: "approved by the operator of the external-validation run"}' \
    > "$WORK/decision.json"
  printf '$ POST /approvals/%s/decide (approve, reviewed scope hash)\n' "$id" >> "$OUT/commands.log"
  api "/approvals/$id/decide" -X POST --data @"$WORK/decision.json" > "$OUT/approval-$id-decided.json"
  local code=$?
  record "approve-$(jq -r .approval_type "$file")" "$code" "POST /approvals/$id/decide"
  return "$code"
}

# follow RUN_ID NAME: poll the run until it ends, approving what it waits for; final RunOut in NAME.json.
follow() {
  local run="$1" name="$2" status pending deadline=$((SECONDS + ${RUN_TIMEOUT_S:-3600}))
  while :; do
    "${BC[@]}" --json status "$run" > "$OUT/$name.json" 2> "$OUT/$name.err"
    status="$(jq -r '.status // empty' "$OUT/$name.json")"
    pending="$(jq -r '.pending_approval_id // empty' "$OUT/$name.json")"
    case "$status" in
      COMPLETED|CANCELLED|FAILED|BUDGET_EXHAUSTED|POLICY_DENIED) break ;;
      WAITING_APPROVAL)
        if [ -n "$pending" ]; then
          approve "$pending"
        else
          "${BC[@]}" --json approval list --case "$(jq -r .case_id "$OUT/$name.json")" > "$WORK/approvals.json" 2>/dev/null
          for id in $(jq -r '(.items // .)[]? | select(.status == "PENDING") | .id' "$WORK/approvals.json"); do approve "$id"; done
        fi ;;
    esac
    if [ "$SECONDS" -gt "$deadline" ]; then log "run $run did not finish in time"; break; fi
    sleep 10
  done
  record "$name" "$status" "run $run verdict $(jq -r '.verdict // "none"' "$OUT/$name.json")"
  log "$name: run $run $status, verdict $(jq -r '.verdict // "none"' "$OUT/$name.json")"
}

summary() {
  {
    echo "{"
    echo "  \"case\": \"$CASE\", \"repo\": \"$REPO_URL\", \"upstream_commit\": \"$REPO_COMMIT\","
    echo "  \"bugged_commit\": \"${BUGGED:-}\", \"fixed_commit\": \"${FIXED:-}\","
    echo "  \"run_id\": \"${RUN_ID:-}\", \"verdict\": \"$(jq -r '.verdict // ""' "$OUT/run.json" 2>/dev/null)\","
    echo "  \"capsule\": \"${CAPSULE_FILE:+$(basename "${CAPSULE_FILE:-}")}\","
    echo "  \"replay_verdict\": \"$(jq -r '.result.verdict // ""' "$OUT/replay.json" 2>/dev/null)\","
    echo "  \"fix_run_id\": \"${FIX_RUN_ID:-}\", \"fix_verdict\": \"$(jq -r '.fix_verdict // .verdict // ""' "$OUT/verify-fix-run.json" 2>/dev/null)\""
    echo "}"
  } > "$OUT/summary.json"
  cat "$OUT/summary.json" >&2
}

# --- 1. The project under test: a throwaway local branch with onboarding, defect and fix -------------------
log "case $CASE: $REPO_URL at $REPO_COMMIT"
REPO="$WORK/repo"
git clone -q "$REPO_URL" "$REPO" && git -C "$REPO" checkout -q -b bugclone-external-validation "$REPO_COMMIT" \
  || stop clone "cannot clone $REPO_URL at $REPO_COMMIT"
gitc() { git -C "$REPO" -c user.name="BugClone external validation" -c user.email="validation@example.invalid" "$@"; }
if [ -f "$CASE_DIR/onboarding.patch" ]; then gitc apply "$CASE_DIR/onboarding.patch" || stop onboarding "onboarding.patch does not apply"; fi
cp -R "$CASE_DIR/onboarding/." "$REPO/"
gitc add -A && gitc commit -q -m "chore: onboard to BugClone (external validation, throwaway branch)"
gitc apply "$CASE_DIR/defect.patch" || stop defect "defect.patch does not apply"
gitc commit -q -am "test: synthetic defect for the BugClone external validation (never pushed)"
BUGGED="$(git -C "$REPO" rev-parse HEAD)"
gitc revert --no-edit HEAD > /dev/null
FIXED="$(git -C "$REPO" rev-parse HEAD)"
record repository 0 "base+onboarding $(git -C "$REPO" rev-parse HEAD~2), bugged $BUGGED, fixed $FIXED"
git -C "$REPO" worktree add -q --detach "$WORK/bugged-checkout" "$BUGGED"

# --- 2. Project and source (Getting started, step by step with the CLI) ------------------------------------
bc project-create project create --name "ev-$CASE-$(date -u +%H%M%S)" || stop project-create "project create failed"
PROJECT="$(jq -r .id "$OUT/project-create.json")"
# As documented before this validation: --repo without --upload (expected to be refused by the Docker stack).
bc source-add-repo source add --project "$PROJECT" --repo "$REPO" --commit "$BUGGED" --subdir "$SUBDIR"
if [ "$(jq -r '.id // empty' "$OUT/source-add-repo.json")" != "" ]; then
  cp "$OUT/source-add-repo.json" "$OUT/source-add.json"
else
  bc source-add source add --project "$PROJECT" --repo "$REPO" --commit "$BUGGED" --subdir "$SUBDIR" --upload \
    || stop source-add "source add --upload failed"
fi
SOURCE="$(jq -r .id "$OUT/source-add.json")"

# --- 3. Case, evidence, analysis ------------------------------------------------------------------------------
bc case-create case create --project "$PROJECT" --title "$CASE_TITLE" --expected "$CASE_EXPECTED" \
  --observed "$CASE_OBSERVED" --source "$SOURCE" --data-mode synthetic-only || stop case-create "case create failed"
CASE_ID="$(jq -r .id "$OUT/case-create.json")"
cp "$CASE_DIR/report.log" "$WORK/report.log"
bc case-attach case attach "$CASE_ID" "$WORK/report.log" --role log
bc plan-analyze plan analyze "$CASE_ID"
for _ in $(seq 1 60); do
  case "$(jq -r '.status // empty' "$OUT/plan-analyze.json" "$OUT/plan-show.json" 2>/dev/null | tail -1)" in
    PENDING|RUNNING) sleep 5; bc plan-show plan show "$CASE_ID" ;;
    *) break ;;
  esac
done
[ -f "$OUT/plan-show.json" ] || bc plan-show plan show "$CASE_ID"
log "analysis: $(jq -c '{status, verdict_hint, plan: (.plan.plan_id // null), missing: [.missing_inputs[]?.field]}' "$OUT/plan-show.json" 2>/dev/null)"

# --- 4. Human-written plan, approval, reproduction -----------------------------------------------------------
sed "s/__CASE_ID__/$CASE_ID/" "$CASE_DIR/plan.yaml" > "$WORK/plan.yaml"
bc plan-submit plan submit "$CASE_ID" --file "$WORK/plan.yaml" || stop plan-submit "plan submit failed"
PLAN_ID="$(jq -r .plan.plan_id "$OUT/plan-submit.json")"
approve "$(jq -r .plan_approval_id "$OUT/plan-submit.json")" || stop approve-plan "plan approval failed"
bc run-start run start "$CASE_ID" --plan "$PLAN_ID" --data-mode synthetic-only || stop run-start "run start failed"
RUN_ID="$(jq -r .id "$OUT/run-start.json")"
follow "$RUN_ID" run
bc report report "$RUN_ID"
bc run-datasets run datasets "$RUN_ID"
bc oracle-results run oracle-results "$RUN_ID"
bc events events "$RUN_ID"
[ "$(jq -r .verdict "$OUT/run.json")" = "VERIFIED_REPRODUCTION" ] || stop reproduce "verdict $(jq -r .verdict "$OUT/run.json")"

# --- 5. Capsule: export (approval), verify, offline replay ---------------------------------------------------
CAPSULE_FILE="$WORK/$CASE.bcz"
bc export export "$RUN_ID" --output "$CAPSULE_FILE"
pending="$(jq -r '.approval.id // empty' "$OUT/export.json")"
if [ -n "$pending" ]; then
  # Running export again would request a new capsule and a new approval: download the approved one.
  approve "$pending" || stop approve-export "export approval failed"
  bc capsule-download capsule download "$(jq -r .capsule.id "$OUT/export.json")" --output "$CAPSULE_FILE" \
    || stop export "capsule download failed"
fi
[ -s "$CAPSULE_FILE" ] || stop export "no capsule file"
bc signing-key capsule signing-key
jq -r .public_key_pem "$OUT/signing-key.json" > "$WORK/capsule-ed25519.pub.pem"
bc capsule-inspect capsule inspect "$CAPSULE_FILE"
bc capsule-verify capsule verify "$CAPSULE_FILE" --public-key "$WORK/capsule-ed25519.pub.pem" --require-signature \
  || stop capsule-verify "capsule verify failed"
bc replay replay "$CAPSULE_FILE" --public-key "$WORK/capsule-ed25519.pub.pem" --require-signature \
  --source "$WORK/bugged-checkout" --allow-dependency-egress --expect defect --work-dir "$WORK/replay"

# --- 6. Fix verification against the fixed commit ------------------------------------------------------------
bc source-add-fixed source add --project "$PROJECT" --repo "$REPO" --commit "$FIXED" --subdir "$SUBDIR" --upload \
  || stop source-add-fixed "source add (fixed) failed"
FIXED_SOURCE="$(jq -r .id "$OUT/source-add-fixed.json")"
bc verify-fix verify-fix "$CAPSULE_FILE" --source "$FIXED_SOURCE" --no-wait || stop verify-fix "verify-fix failed to start"
FIX_RUN_ID="$(jq -r .id "$OUT/verify-fix.json")"
follow "$FIX_RUN_ID" verify-fix-run
bc verify-fix-report report "$FIX_RUN_ID"
summary
