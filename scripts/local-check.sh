#!/usr/bin/env bash
# Local check: runs what CI runs, before every push (Belayline harness, CI-BASELINE.md §3, skill /local-check).
# Usage: scripts/local-check.sh [--quick | --full]
#   --full   (default) every step, as CI runs them
#   --quick  only the steps whose paths changed against the integration branch (LOCAL_CHECK_BASE, otherwise
#            origin/HEAD, origin/main or origin/master); with no base found, every step runs
# Ends with a summary: what ran, what was skipped and why, then "Result: OK | FAILED | INCOMPLETE".
# Exit codes: 0 OK; 1 FAILED (a step failed); 2 INCOMPLETE (a step could not run: missing tool, other host, or no
# step declared; never reported as green); 64 usage error.
# Never pushes, needs no secret; writes nothing outside the repository but the tools' own caches.
#
# The steps live between the "steps" markers, one per CI step, with the CI step's name and command:
#   step "<CI step name>" "<tools>" "<paths>" <<'CMD'
#   <the command, as in the workflow's run:>
#   CMD
# <tools>: commands that must exist (`docker` also needs a running daemon); `os:<uname -s>` (os:Darwin) limits the
#          step to that host, it is skipped elsewhere and the result is INCOMPLETE.
# <paths>: space-separated globs of the files the step checks, used by --quick ("" = the step always runs).
set -uo pipefail

usage() { printf 'usage: %s [--quick | --full]\n' "$0" >&2; exit 64; }
MODE=full
[ $# -le 1 ] || usage
case "${1:-}" in
  "" | --full) ;;
  --quick) MODE=quick ;;
  -h | --help) sed -n '2,/^set /p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
  *) usage ;;
esac
ROOT="$(git rev-parse --show-toplevel 2>/dev/null)" || { echo "local-check: not inside a git repository" >&2; exit 64; }
cd "$ROOT" || exit 64

LINES=()
MISSING=()
COUNT=0
FAILED=0
INCOMPLETE=0
NOTE=""
CHANGED=""
if [ "$MODE" = quick ]; then
  BASE="${LOCAL_CHECK_BASE:-}"
  if [ -z "$BASE" ]; then
    for ref in "$(git symbolic-ref -q --short refs/remotes/origin/HEAD 2>/dev/null)" origin/main origin/master; do
      if [ -n "$ref" ] && git rev-parse -q --verify "$ref^{commit}" >/dev/null; then BASE="$ref"; break; fi
    done
  fi
  if [ -n "$BASE" ] && MERGE_BASE="$(git merge-base "$BASE" HEAD 2>/dev/null)"; then
    # Committed, staged and unstaged changes since the merge base, plus untracked files; --no-renames lists a rename as
    # a deletion plus an addition, so the checks of the old path run too
    CHANGED="$({ git diff --no-renames --name-only "$MERGE_BASE"; git ls-files --others --exclude-standard; } | sort -u)"
    NOTE="quick: changes since $BASE"
  else
    NOTE="quick: no base branch found (set LOCAL_CHECK_BASE), every step runs"
    MODE=full
  fi
fi

record() { LINES+=("$(printf '  %-9s %s' "$1" "$2")"); }

# Does a changed file match one of the globs of $1?
# shellcheck disable=SC2329 # called by step
touches() {
  local pats pat file
  read -ra pats <<<"$1"
  for pat in ${pats[@]+"${pats[@]}"}; do
    while IFS= read -r file; do
      # shellcheck disable=SC2053 # $pat is a glob on purpose
      [[ -n $file && $file == $pat ]] && return 0
    done <<<"$CHANGED"
  done
  return 1
}

# shellcheck disable=SC2329 # called from the steps region, empty in the skeleton
step() {
  local name="$1" tools="$2" paths="$3" cmd tool host="" list missing=() rc
  cmd="$(cat)"
  COUNT=$((COUNT + 1))
  if [ "$MODE" = quick ] && [ -n "$paths" ] && ! touches "$paths"; then
    record skipped "$name (quick: no change in $paths)"
    return 0
  fi
  read -ra list <<<"$tools"
  for tool in ${list[@]+"${list[@]}"}; do
    case "$tool" in
      os:*) [ "$(uname -s)" = "${tool#os:}" ] || host="${tool#os:}" ;;
      docker)
        if ! command -v docker >/dev/null 2>&1; then missing+=(docker)
        elif ! docker info >/dev/null 2>&1; then missing+=("docker daemon"); fi ;;
      *) command -v "$tool" >/dev/null 2>&1 || missing+=("$tool") ;;
    esac
  done
  if [ -n "$host" ]; then
    INCOMPLETE=1
    record skipped "$name (needs a $host host, this one is $(uname -s))"
    return 0
  fi
  if [ ${#missing[@]} -gt 0 ]; then
    INCOMPLETE=1
    MISSING+=("${missing[@]}")
    record missing "$name (tool not found: ${missing[*]})"
    return 0
  fi
  printf '\n==> %s\n' "$name"
  bash --noprofile --norc -e -c "$cmd"
  rc=$?
  if [ "$rc" = 0 ]; then record ok "$name"; else FAILED=1; record FAILED "$name (exit $rc)"; fi
}

finish() {
  if [ "$COUNT" = 0 ]; then
    INCOMPLETE=1
    record missing "no step declared: fill in the steps region of $0 (skill /local-check)"
  fi
  printf '\n== local-check summary (%s) ==\n' "$MODE"
  [ -z "$NOTE" ] || printf '  %s\n' "$NOTE"
  printf '%s\n' ${LINES[@]+"${LINES[@]}"}
  if [ "$FAILED" = 1 ]; then
    echo "Result: FAILED"
    exit 1
  elif [ "$INCOMPLETE" = 1 ]; then
    if [ ${#MISSING[@]} -gt 0 ]; then
      echo "Result: INCOMPLETE (missing: $(printf '%s\n' "${MISSING[@]}" | sort -u | paste -sd, - | sed 's/,/, /g'))"
    else
      echo "Result: INCOMPLETE (steps not run, see above)"
    fi
    exit 2
  fi
  echo "Result: OK"
  exit 0
}

# >>> steps
step "pre-commit (same hooks as local, unit tests included)" "pipx" "" <<'CMD'
pipx run pre-commit run --all-files --show-diff-on-failure
CMD
step "gitleaks (full history)" "pipx" "" <<'CMD'
pipx run pre-commit run gitleaks-history --hook-stage manual
CMD
# <<< steps

finish
