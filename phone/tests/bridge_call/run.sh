#!/usr/bin/env bash
# Calls through the app as it runs: SIPp callers on the phone side, a staff member in Chromium on
# the app's side, and the bridge between them, on one LiveKit server.
#   1. hold: the caller asks for a person and waits with hold music; staff join and each side says
#      a line. 2. An admin revokes the phone line's sessions. 3. staff-first: staff join while the
#      assistant has the caller, say their line, hear the caller's, and leave; the assistant comes
#      back. 4. wrong-password: the bridge's sign-in is refused once and it gives up on the call.
# usage: phone/tests/bridge_call/run.sh [--scripted]
#   Install the protobase command globally and run bun install first. Install Chromium with
#   `bunx playwright install chromium`. Use --scripted to use prerecorded assistant audio
#   and scripted hold and handoff, or set the voice model key in phone/.env or the environment.
# It serves a built app on port 5173 with its own database and phone stack. Stop your own
# app server and phone stack first. Writes the app bundle and recordings to BRIDGE_CALL_OUT,
# by default a new private directory under /tmp.
set -euo pipefail
phone=$(cd "$(dirname "$0")/../.." && pwd -P)
root=$(dirname "$phone")
out=${BRIDGE_CALL_OUT:-$(mktemp -d /tmp/call-center-bridge-call.XXXXXX)}
mkdir -p "$out"
out=$(cd "$out" && pwd -P)
echo "writing to $out"
export SIP_CALL_OUT=$out
cd "$phone"
rm -f "${out:?}"/hold* "${out:?}"/staff-first* "${out:?}"/wrong-password* "${out:?}/sessions.txt"
# The driver imports postgres, which the global protobase command has beside it.
protobase=$(bun -e 'console.log(require("node:fs").realpathSync(Bun.which("protobase")))')
NODE_PATH=$(cd "$(dirname "$protobase")/../../.." && pwd -P)
export NODE_PATH
run_id=$(openssl rand -hex 6)
project="bridge-test-$run_id"
compose=(docker compose --project-name "$project" -f compose.yaml)
case "${1:-}" in
  --scripted)
    compose+=(-f tests/bridge_call/compose.scripted.yaml)
    export OPENAI_API_KEY=
    ;;
  "") ;;
  *) echo "usage: $0 [--scripted]" >&2; exit 2 ;;
esac
# a setting from the environment, else from phone/.env, as compose takes it
setting() {
  if [ -z "${!1:-}" ] && [ -f .env ]; then
    export "$1=$(uv run --locked python -c \
      'import sys; from dotenv import dotenv_values; print(dotenv_values(".env").get(sys.argv[1]) or "")' "$1")"
  fi
  [ -n "${!1:-}" ] || { echo "set $1 in phone/.env" >&2; exit 1; }
}
if [ "${1:-}" != --scripted ]; then setting OPENAI_API_KEY; fi
setting LIVEKIT_API_KEY
setting LIVEKIT_API_SECRET

# This run places distinct SIP calls in its own phone stack and database.
password() { openssl rand -hex 16; }
export ADMIN_EMAIL="admin-$run_id@example.com" ADMIN_PASSWORD=$(password)
export STAFF_EMAIL="agent-$run_id@example.com" STAFF_PASSWORD=$(password)
export PHONE_LINE_EMAIL="phone-line-$run_id@example.com" PHONE_LINE_PASSWORD=$(password)
PHONE_LINE_SECRET="whsec_$(openssl rand -base64 32)"
export APP_URL=http://localhost:5173
export PROTOBASE_SECRET=$(password)
export BRIDGE_TEST_HOLD_CALLER="$((16#$run_id))1"
staff_first_caller="$((16#$run_id))2"
wrong_password_caller="$((16#$run_id))3"
export CALL_CENTER_URL="$APP_URL/api/functions/phone-line" CALL_CENTER_SECRET=$PHONE_LINE_SECRET
export SIP_TRUNK_FILE=./sip/inbound-trunk.json

if curl -s -o /dev/null "$APP_URL/" || curl -s -o /dev/null http://127.0.0.1:7880/; then
  echo "stop the app and phone stack that are already running on ports 5173 and 7880 first" >&2
  exit 1
fi

db="$project-db"
app=
staff=
cleanup() {
  local status=$?
  if [ -n "$staff" ]; then
    kill "$staff" 2>/dev/null || true
    wait "$staff" 2>/dev/null || true
  fi
  if [ -n "$app" ]; then kill "$app" 2>/dev/null || true; fi
  "${compose[@]}" --profile test down -v --remove-orphans --rmi local >&2 || status=1
  if docker container inspect "$db" >/dev/null 2>&1; then
    docker rm -fv "$db" >&2 || status=1
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
db_password=$(password)
docker run --name "$db" -d -p 127.0.0.1::5432 -e POSTGRES_PASSWORD="$db_password" \
  postgres:18 postgres -c wal_level=logical >/dev/null
db_port=$(docker port "$db" 5432/tcp)
export DATABASE_URL="postgres://postgres:$db_password@${db_port%:*}:${db_port##*:}/postgres"
for _ in $(seq 60); do docker exec "$db" pg_isready -h 127.0.0.1 >/dev/null && break; sleep 1; done
(cd "$root" && bun run db:migrate)
create() { (cd "$root" && bun run --silent protobase users create "$1" --role "$2" --password-stdin <<<"$3" >/dev/null); }
create "$ADMIN_EMAIL" admin "$ADMIN_PASSWORD"
create "$STAFF_EMAIL" agent "$STAFF_PASSWORD"
create "$PHONE_LINE_EMAIL" phone_line "$PHONE_LINE_PASSWORD"

(cd "$root" && bun run build --out "$out/app" >"$out/build.log" 2>&1) || {
  echo "the app did not build, see $out/build.log" >&2; exit 1;
}
(cd "$root" && PORT=5173 PROTOBASE_HOST=127.0.0.1 PROTOBASE_URL=$APP_URL \
  LIVEKIT_URL=ws://127.0.0.1:7880 LIVEKIT_API_KEY=$LIVEKIT_API_KEY \
  LIVEKIT_API_SECRET=$LIVEKIT_API_SECRET PHONE_LINE_SECRET=$PHONE_LINE_SECRET \
  exec bun "$protobase" serve "$out/app" >"$out/app.log" 2>&1) &
app=$!
for _ in $(seq 60); do
  curl -sf -o /dev/null "$APP_URL/" && break
  kill -0 "$app" 2>/dev/null || break
  sleep 1
done
curl -sf -o /dev/null "$APP_URL/" || { echo "the app did not start, see $out/app.log" >&2; exit 1; }
export STAFF_PAGE="$out/staff-page.js" CLIPS_DIR="$phone/tests/sip_call"
# The page imports @protobase/client, which the dev image has one folder above the app.
docker run --rm -v "$root:/workspace/app:ro" -w /workspace/app ghcr.io/prototeamhq/protobase-dev:0.173.1 \
  bun build phone/tests/bridge_call/staff-page.ts --target browser --format esm >"$STAFF_PAGE"

"${compose[@]}" --profile test build agent bridge sip-setup sip-call
"${compose[@]}" up -d
started() { docker inspect -f '{{.State.StartedAt}}' "$("${compose[@]}" ps -q "$1")"; }
registered() { "${compose[@]}" logs --since "$(started "$1")" "$1" | grep -F "registered worker" >/dev/null; }
wait_registered() {
  for _ in $(seq 60); do registered "$1" && return; sleep 1; done
  echo "the $1 did not register" >&2
  exit 1
}
wait_registered agent
wait_registered bridge

driver_file="$phone/tests/bridge_call/driver.ts"
driver() { bun "$driver_file" "$out" "$@"; }
# call <scenario> <caller number> <seconds> <lines>
call() {
  name=$1
  caller=$2
  shift 2
  bun "$driver_file" "$out" "$name" "$caller" >"$out/$name-driver.log" 2>&1 &
  staff=$!
  until [ -e "$out/$name-ready" ]; do
    kill -0 "$staff" 2>/dev/null || {
      echo "the staff side of $name did not start, see $out/$name-driver.log" >&2; exit 1;
    }
    sleep 0.2
  done
  "${compose[@]}" --profile test run --rm --no-deps sip-call sh bridge_call.sh "$name" "$caller" "$@"
  wait "$staff" || { echo "the staff side of $name failed, see $out/$name-driver.log" >&2; exit 1; }
  staff=
}

call hold "$BRIDGE_TEST_HOLD_CALLER" 70 8:person.wav 50:caller-line.wav
driver sessions
driver revoke
driver sessions
call staff-first "$staff_first_caller" 60 22:person.wav 30:caller-line.wav
driver sessions

# the bridge's log of the calls above, before it is recreated
"${compose[@]}" logs bridge >"$out/bridge.log"

# a wrong password: the bridge gives up on the call, which stays with the assistant
since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
PHONE_LINE_PASSWORD="wrong-$PHONE_LINE_PASSWORD" "${compose[@]}" up -d --no-deps --force-recreate bridge
wait_registered bridge
bun "$driver_file" "$out" wrong-password "$wrong_password_caller" >"$out/wrong-password-driver.log" 2>&1 &
staff=$!
"${compose[@]}" --profile test run --rm --no-deps sip-call sh bridge_call.sh wrong-password "$wrong_password_caller" 20
wait "$staff" || { echo "the disconnected caller check failed, see $out/wrong-password-driver.log" >&2; exit 1; }
staff=
sleep 10
"${compose[@]}" logs --since "$since" bridge >"$out/wrong-password-bridge.log"

"${compose[@]}" logs agent >"$out/agent.log"
checked=0
uv run python tests/bridge_call/check_bridge_call.py "$out" "$phone/tests/sip_call" || checked=1
uv run python tests/bridge_call/check_sign_in.py "$out" || checked=1
exit "$checked"
