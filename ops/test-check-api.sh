#!/usr/bin/env bash
# Проверка check-api.sh на локальном фальшивом сервере.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
W=$(mktemp -d); pids=(); trap 'kill "${pids[@]}" 2>/dev/null || true; rm -rf "$W"' EXIT
A=$(printf 'a%.0s' {1..40}); B=$(printf 'b%.0s' {1..40})
mkdir -p "$W/ok" "$W/old"; printf '{"status":"ok","version":"%s"}' "$A" > "$W/ok/health"; printf '{"status":"ok","version":"%s"}' "$B" > "$W/old/health"
python3 -m http.server 18771 --bind 127.0.0.1 -d "$W/ok" >/dev/null 2>&1 & pids+=($!)
python3 -m http.server 18772 --bind 127.0.0.1 -d "$W/old" >/dev/null 2>&1 & pids+=($!)
sleep 2
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
run() { API_URL=$1 RETRIES=2 DELAY=0 "$here/check-api.sh" "$2" "$3" >/dev/null 2>&1; }
run http://127.0.0.1:18771 "$A" 1 || fail "нужная версия не принята"
run http://127.0.0.1:18772 "$A" 1 && fail "чужая версия принята при required=1"
run http://127.0.0.1:18772 "$A" 0 && fail "чужая версия принята при required=0"
run http://127.0.0.1:18799 "$A" 1 && fail "нет ответа принят при required=1"
run http://127.0.0.1:18799 "$A" 0 || fail "нет ответа при required=0 должен быть допустим"
run http://127.0.0.1:18771 "zz" 1 && fail "плохой sha принят"
echo "check-api: все проверки прошли"
