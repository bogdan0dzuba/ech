#!/usr/bin/env bash
# Проверка check-health.sh на локальном сервере: успех, чужая версия, недоступный сайт.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap '[[ -z "${PID:-}" ]] || kill "$PID" 2>/dev/null || true; rm -rf "$T"' EXIT
A=$(printf 'a%.0s' {1..40}); B=$(printf 'b%.0s' {1..40})
echo '<title>x</title>' > "$T/index.html"; echo "$A" > "$T/version.txt"
python3 -m http.server 18080 --bind 127.0.0.1 -d "$T" >/dev/null 2>&1 & PID=$!
sleep 1
export BASE_URL=http://127.0.0.1:18080 RETRIES=2 DELAY=1
"$here/check-health.sh" "$A" >/dev/null || { echo "ПРОВАЛ: верная версия не принята"; exit 1; }
if "$here/check-health.sh" "$B" >/dev/null 2>&1; then echo "ПРОВАЛ: чужая версия принята"; exit 1; fi
if "$here/check-health.sh" "bad" >/dev/null 2>&1; then echo "ПРОВАЛ: плохой sha принят"; exit 1; fi
kill $PID; wait $PID 2>/dev/null || true; unset PID
if "$here/check-health.sh" "$A" >/dev/null 2>&1; then echo "ПРОВАЛ: недоступный сайт принят"; exit 1; fi
echo "check-health: все проверки прошли"
