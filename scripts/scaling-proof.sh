#!/usr/bin/env bash
# Scaling proof: send a burst of test mail into the cluster and record how the Workers
# scale up, drain the queue and come back to their floor.
#
#   scripts/scaling-proof.sh [--count 50] [--interval 5] [--timeout 900]
#                            [--context k3d-alc] [--namespace alc] [--out-dir scaling-proof]
#                            [--apply-demo-values]
#
# It changes nothing in the cluster by itself, except sending the burst (through
# `python -m alc.devtools` in the scheduler pod; developer tools must be on). With
# --apply-demo-values it first runs `make demo-scaling` (floor 0, quick scale-down) and,
# at the end (also after a failure or Ctrl-C), `make default-scaling` to put the previous
# values back, unless the demo values were already in place; if that fails it says so
# loudly and exits non-zero.
# Every --interval seconds it samples the alc-worker Deployment, the HPA that KEDA made
# for the ScaledObject, and the JetStream consumer, until the queue is empty and the
# replicas are back at the floor, or --timeout. It prints a timeline and writes a
# Markdown report (counts only, no mail content) to --out-dir (git-ignored).
#
# Test hook: SCALING_PROOF_TICK=<s> replaces the wall clock by sample number x <s> and
# skips the sleeps (tests/test_scaling_proof.py runs this script against a stub kubectl).

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COUNT=50
INTERVAL=5
TIMEOUT=900
CONTEXT="k3d-alc"
NAMESPACE="alc"
OUT_DIR="$ROOT/scaling-proof"
APPLY_DEMO=0
TICK="${SCALING_PROOF_TICK:-}"

usage() {
  sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --count) COUNT="$2"; shift 2 ;;
    --interval) INTERVAL="$2"; shift 2 ;;
    --timeout) TIMEOUT="$2"; shift 2 ;;
    --context) CONTEXT="$2"; shift 2 ;;
    --namespace) NAMESPACE="$2"; shift 2 ;;
    --out-dir) OUT_DIR="$2"; shift 2 ;;
    --apply-demo-values) APPLY_DEMO=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

for value in "$COUNT" "$INTERVAL" "$TIMEOUT"; do
  [[ "$value" =~ ^[0-9]+$ ]] || { echo "ERROR: --count, --interval and --timeout take whole numbers." >&2; exit 2; }
done
if (( COUNT < 1 || COUNT > 500 )); then
  echo "ERROR: --count must be between 1 and 500." >&2
  exit 2
fi

k() { kubectl --context "$CONTEXT" -n "$NAMESPACE" "$@"; }
fail() { echo "ERROR: $*" >&2; exit 2; }

# JSON field from the last JSON line of stdin ("" when missing or null).
json_field() {
  python3 -c '
import json, sys
lines = [l for l in sys.stdin.read().splitlines() if l.strip().startswith("{")]
data = json.loads(lines[-1]) if lines else {}
value = data.get(sys.argv[1])
print("" if value is None else value)
' "$1"
}

# --- preconditions -----------------------------------------------------------------

command -v kubectl >/dev/null || fail "kubectl is not installed."
command -v python3 >/dev/null || fail "python3 is needed to read the tool's JSON output."
k get deploy alc-worker -o name >/dev/null 2>&1 \
  || fail "Deployment alc-worker not found in context $CONTEXT, namespace $NAMESPACE. Is the cluster up (make up)?"
k get scaledobject alc-worker -o name >/dev/null 2>&1 \
  || fail "ScaledObject alc-worker not found. Is KEDA installed (make up)?"
k get deploy alc-scheduler -o name >/dev/null 2>&1 \
  || fail "Deployment alc-scheduler not found; the burst is sent from the scheduler pod."
dev_tools="$(k get deploy alc-scheduler -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="DEV_TOOLS_ENABLED")].value}')"
[[ "$dev_tools" == "true" ]] \
  || fail "Developer tools are off in the cluster (config.devToolsEnabled); the burst needs them."

floor_now() { k get scaledobject alc-worker -o jsonpath='{.spec.minReplicaCount}'; }

# The demo values are put back to the defaults at the end, however the script ends,
# when applying them changed the floor (they were not in place before).
RESTORE=0
restore_values() {
  local status=$?
  (( RESTORE )) || return "$status"
  RESTORE=0
  echo "Restoring the previous values (make default-scaling) ..."
  if ! make -C "$ROOT" default-scaling; then
    {
      echo
      echo "!!! The demo values (floor 0, quick scale-down) are STILL APPLIED."
      echo "!!! Run 'make default-scaling' to put the default Worker floor back."
    } >&2
    (( status == 0 )) && status=3
  fi
  return "$status"
}
trap 'restore_values; exit $?' EXIT
trap 'exit 130' INT TERM

if (( APPLY_DEMO )); then
  FLOOR_BEFORE="$(floor_now)"
  echo "Applying the demo values (make demo-scaling) ..."
  make -C "$ROOT" demo-scaling
  [[ "$(floor_now)" != "$FLOOR_BEFORE" ]] && RESTORE=1
fi

FLOOR="$(floor_now)"
CEILING="$(k get scaledobject alc-worker -o jsonpath='{.spec.maxReplicaCount}')"
FLOOR="${FLOOR:-0}"
[[ "$FLOOR" =~ ^[0-9]+$ ]] || fail "Could not read the ScaledObject's minReplicaCount."
HPA="$(k get hpa -l scaledobject.keda.sh/name=alc-worker -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)"

status_json() { k exec deploy/alc-scheduler -- python -m alc.devtools status 2>/dev/null || true; }
before="$(status_json)"
REDELIVERED_BEFORE="$(json_field redelivered <<<"$before")"
INITIAL="$(k get deploy alc-worker -o jsonpath='{.spec.replicas}')"
INITIAL="${INITIAL:-0}"

# --- the burst -----------------------------------------------------------------------

STARTED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
START="$(date +%s)"
echo "Sending a burst of $COUNT test mails through the scheduler pod ..."
burst="$(k exec deploy/alc-scheduler -- python -m alc.devtools burst --count "$COUNT")" \
  || fail "The burst could not be sent: $burst"
SENT="$(json_field sent <<<"$burst")"
QUEUED="$(json_field queued <<<"$burst")"
echo "Sent $SENT, queued $QUEUED. Floor $FLOOR, ceiling $CEILING, replicas before $INITIAL."

# --- sampling ------------------------------------------------------------------------

ROWS=()
PEAK=0
FIRST_UP=""
DRAINED=""
BACK=""
OUTCOME="timed out"
sample=0
last_status=""

printf '%6s  %7s  %7s  %5s  %7s  %6s  %8s\n' "t (s)" "wanted" "ready" "hpa" "active" "queue" "done"
while :; do
  sample=$((sample + 1))
  if [[ -n "$TICK" ]]; then
    t=$(( (sample - 1) * TICK ))
  else
    t=$(( $(date +%s) - START ))
  fi
  read -r wanted ready <<<"$(k get deploy alc-worker -o jsonpath='{.spec.replicas} {.status.readyReplicas}') " || true
  wanted="${wanted:-0}"; ready="${ready:-0}"
  hpa_desired="-"
  [[ -n "$HPA" ]] && hpa_desired="$(k get hpa "$HPA" -o jsonpath='{.status.desiredReplicas}' 2>/dev/null || echo -)"
  active="$(k get scaledobject alc-worker -o jsonpath='{.status.conditions[?(@.type=="Active")].status}' 2>/dev/null || true)"
  last_status="$(status_json)"
  pending="$(json_field pending <<<"$last_status")"
  ack_pending="$(json_field ack_pending <<<"$last_status")"
  classified="$(json_field burst_classified <<<"$last_status")"
  total="$(json_field burst_total <<<"$last_status")"
  unclassified="$(json_field burst_unclassified <<<"$last_status")"
  queue="?"
  [[ -n "$pending" && -n "$ack_pending" ]] && queue=$((pending + ack_pending))

  printf '%6s  %7s  %7s  %5s  %7s  %6s  %8s\n' "$t" "$wanted" "$ready" "${hpa_desired:--}" "${active:--}" "$queue" "${classified:-?}/${total:-?}"
  ROWS+=("| $t | $wanted | $ready | ${hpa_desired:--} | ${active:--} | $queue | ${classified:-?}/${total:-?} |")

  (( ready > PEAK )) && PEAK=$ready
  if [[ -z "$FIRST_UP" ]] && (( wanted > INITIAL )); then FIRST_UP=$t; fi
  if [[ -z "$DRAINED" && "$queue" == "0" && "$unclassified" == "0" ]]; then DRAINED=$t; fi
  if [[ -n "$DRAINED" && -z "$BACK" ]] && (( wanted == FLOOR && ready == FLOOR )); then
    BACK=$t
    OUTCOME="completed"
    break
  fi
  if (( t >= TIMEOUT )); then
    break
  fi
  [[ -z "$TICK" ]] && sleep "$INTERVAL"
done

# --- result --------------------------------------------------------------------------

after="$last_status"
TOTAL="$(json_field burst_total <<<"$after")"
CLASSIFIED="$(json_field burst_classified <<<"$after")"
UNCLASSIFIED="$(json_field burst_unclassified <<<"$after")"
OVER="$(json_field burst_over_max_deliver <<<"$after")"
IN_CONVERSATION="$(json_field burst_in_conversation <<<"$after")"
MAX_DELIVER="$(json_field max_deliver <<<"$after")"
REDELIVERED_AFTER="$(json_field redelivered <<<"$after")"
REDELIVERED="?"
if [[ -n "$REDELIVERED_BEFORE" && -n "$REDELIVERED_AFTER" ]]; then
  REDELIVERED=$((REDELIVERED_AFTER - REDELIVERED_BEFORE))
fi
secs() { [[ -n "$1" ]] && echo "$1 s" || echo "not reached"; }
LOST="${UNCLASSIFIED:-?}"
verdict="PASS"
if [[ "$OUTCOME" != "completed" || "$LOST" != "0" || "${OVER:-?}" != "0" || "${IN_CONVERSATION:-?}" != "0" ]] || (( PEAK <= INITIAL )); then
  verdict="FAIL"
fi

mkdir -p "$OUT_DIR"
REPORT="$OUT_DIR/scaling-proof-$(date -u +%Y%m%dT%H%M%SZ).md"
{
  echo "# Scaling proof, $STARTED_AT"
  echo
  echo "**Result: $verdict** ($OUTCOME)"
  echo
  echo "| | |"
  echo "|---|---|"
  echo "| Burst | $SENT test mails sent, $QUEUED queued (stand-in classifier, no language-model calls) |"
  echo "| Floor / ceiling | $FLOOR / $CEILING |"
  echo "| Replicas before | $INITIAL |"
  echo "| Peak ready replicas | $PEAK |"
  echo "| Time to first scale-up | $(secs "$FIRST_UP") |"
  echo "| Drain time (queue empty, every burst mail categorised) | $(secs "$DRAINED") |"
  echo "| Time back to the floor | $(secs "$BACK") |"
  echo "| Burst mails categorised | ${CLASSIFIED:-?} of ${TOTAL:-?} |"
  echo "| Burst mails lost (not categorised at the end) | $LOST |"
  echo "| Burst mails claimed more than max_deliver ($MAX_DELIVER) times | ${OVER:-?} |"
  echo "| Burst mails in a Conversation (must be 0) | ${IN_CONVERSATION:-?} |"
  echo "| Messages redelivered during the run | $REDELIVERED |"
  echo
  echo "Sampled every $INTERVAL s from context \`$CONTEXT\`, namespace \`$NAMESPACE\`; timeout $TIMEOUT s."
  echo
  echo "## Timeline"
  echo
  echo "| t (s) | wanted | ready | HPA desired | KEDA active | queue | categorised |"
  echo "|---:|---:|---:|---:|---|---:|---:|"
  printf '%s\n' "${ROWS[@]}"
  echo
  echo "Remove the burst mail afterwards on the Architecture page (\"Remove burst mail\") or with"
  echo "\`kubectl --context $CONTEXT -n $NAMESPACE exec deploy/alc-scheduler -- python -m alc.devtools remove\`."
} >"$REPORT"

echo
echo "Result: $verdict ($OUTCOME). Peak $PEAK ready, first scale-up $(secs "$FIRST_UP"), drained $(secs "$DRAINED"), back at the floor $(secs "$BACK")."
echo "Lost: $LOST. Over max_deliver: ${OVER:-?}. In a Conversation: ${IN_CONVERSATION:-?}."
echo "Report: $REPORT"
[[ "$verdict" == "PASS" ]]
