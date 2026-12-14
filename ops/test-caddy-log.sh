#!/usr/bin/env bash
# Проверка на настоящем Caddy: журнал ошибок не содержит ключ отчета бесплатного аудита и строку запроса (Issue #202).
# Берет блок `log { ... }` из боевого ops/Caddyfile (caddy adapt), поднимает временный Caddy на 127.0.0.1 с проксированием
# на закрытый порт (каждый запрос дает ошибку 502 в журнале ошибок, как на боевом сервере при остановленном API),
# шлет запросы с «ключом» и секретами и проверяет, что в журнале их нет, а обычный адрес остался.
# Запуск: CADDY=/путь/к/caddy ops/test-caddy-log.sh (без CADDY берется caddy из PATH). Права root не нужны.
set -Eeuo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
CADDY=${CADDY:-caddy}
command -v "$CADDY" >/dev/null || { echo "нет caddy (укажите CADDY=/путь/к/caddy)"; exit 2; }
command -v curl >/dev/null && command -v python3 >/dev/null || { echo "нужны curl и python3"; exit 2; }
work=$(mktemp -d); pid=''
cleanup() { [[ -z "$pid" ]] || kill "$pid" 2>/dev/null || true; wait 2>/dev/null || true; rm -rf "$work"; }
trap cleanup EXIT
port=$((20000 + RANDOM % 20000))
"$CADDY" adapt --config Caddyfile --adapter caddyfile > "$work/adapted.json" 2>/dev/null || { echo "ПРОВАЛ: caddy adapt не разобрал ops/Caddyfile"; exit 1; }
python3 -I - "$work/adapted.json" "$work/run.json" "$port" <<'PY'
import json, sys
src, dst, port = sys.argv[1], sys.argv[2], sys.argv[3]
logging = json.load(open(src))["logging"]
assert logging["logs"]["default"]["encoder"]["format"] == "filter", "в Caddyfile нет фильтра журнала"
json.dump({
    "admin": {"disabled": True},
    "logging": logging,
    "apps": {"http": {"servers": {"t": {
        "listen": ["127.0.0.1:" + port],
        "routes": [{"handle": [{"handler": "reverse_proxy", "upstreams": [{"dial": "127.0.0.1:1"}]}]}],
    }}}},
}, open(dst, "w"))
PY
"$CADDY" run --config "$work/run.json" > "$work/log.txt" 2>&1 &
pid=$!
for _ in $(seq 1 50); do curl -s -o /dev/null "http://127.0.0.1:$port/ready" && break; sleep 0.2; done
key=AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-aBcDe   # 43 знака, как ключ отчета
(( ${#key} == 43 )) || { echo "ошибка теста: ключ ${#key} знаков"; exit 2; }
req() { curl -s -o /dev/null -H 'X-Telegram-Bot-Api-Secret-Token: HOOKSECRET123' "$@" || true; }
base=http://127.0.0.1:$port
req "$base/public/audit/$key"
req "$base/public/audit/$key/lead"
req "$base/public/audit/$key/pdf"
req --path-as-is "$base/public/%61udit/$key"
req --path-as-is "$base/PUBLIC/AUDIT/$key"
req --path-as-is "$base/public/audit%2F$key"
req "$base/x?k=$key"
req "$base/auth/yandex/callback?code=SECRETCODE&state=SECRETSTATE"
req "$base/auth/yandex/callback?%63ode=SECRETCODE2&Code=SECRETCODE3"
req "$base/health"
sleep 1
kill "$pid"; wait "$pid" 2>/dev/null || true; pid=''
fails=0
bad() { echo "ПРОВАЛ: $1"; fails=$((fails + 1)); }
n=$(grep -c 'http.log.error' "$work/log.txt" || true)
(( n >= 10 )) || bad "в журнале $n записей об ошибках вместо 10 (запросы не дошли до Caddy или формат журнала изменился)"
for secret in "$key" SECRETCODE SECRETCODE2 SECRETCODE3 SECRETSTATE HOOKSECRET123; do
  ! grep -q "$secret" "$work/log.txt" || bad "в журнале ошибок остался секрет $secret"
done
grep -q '"uri": "/health"' "$work/log.txt" || bad "обычный адрес /health пропал из журнала (фильтр слишком широкий)"
grep -q '"uri": "/public/audit/REDACTED"' "$work/log.txt" || bad "ключ в /public/audit/<ключ> не заменен на REDACTED"
grep -q '"uri": "/public/audit/REDACTED/lead"' "$work/log.txt" || bad "ключ в /public/audit/<ключ>/lead не заменен на REDACTED"
grep -q '"uri": "/auth/yandex/callback?REDACTED"' "$work/log.txt" || bad "строка запроса не заменена на ?REDACTED"
if (( fails )); then echo "--- журнал ---"; grep 'http.log.error' "$work/log.txt" | grep -o '"uri": "[^"]*"' || true; exit 1; fi
echo "ok: ключ отчета и строка запроса не попадают в журнал ошибок Caddy ($n записей проверено)"
