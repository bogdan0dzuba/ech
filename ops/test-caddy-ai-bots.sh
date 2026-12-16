#!/usr/bin/env bash
# Проверка на настоящем Caddy: журнал доступа блогов для службы echo-ai-bots (Issue #611, решение 148 предв., docs/AI-BOTS.md).
# Берет из боевого ops/Caddyfile (caddy adapt) журнал log0 (вывод net UDP) и маршрут блогов с log_skip, поднимает временный
# Caddy на 127.0.0.1 (адрес журнала заменен на временный порт) и проверяет:
# 1) запросы каждого робота из перечня приходят датаграммой, по одной на запрос, и разбираются кодом службы
#    (app/echo_api/ai_bots.py: parse_entry); строку запроса Caddy срезает до отправки;
# 2) запросы людей (обычные браузеры, Яндекс Браузер, приложение Яндекса, без строки агента) не пишутся никуда;
# 3) записи журнала доступа не попадают в общий журнал Caddy (journald): ни при работающей службе, ни при остановленной
#    (в коде Caddy при сбое повторного соединения запись уходит в stderr; для UDP так не бывает, тест это держит);
# 4) остальные сайты сервера (echo-ai.tech, app., api.) в журнал блогов не пишутся (skip_hosts).
# Запуск: CADDY=/путь/к/caddy ops/test-caddy-ai-bots.sh (без CADDY берется caddy из PATH). Права root не нужны.
set -Eeuo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
CADDY=${CADDY:-caddy}
command -v "$CADDY" >/dev/null || { echo "нет caddy (укажите CADDY=/путь/к/caddy)"; exit 2; }
command -v curl >/dev/null && command -v python3 >/dev/null || { echo "нужны curl и python3"; exit 2; }
work=$(mktemp -d); pid=''; lpid=''
cleanup() { for p in "$pid" "$lpid"; do [[ -z "$p" ]] || kill "$p" 2>/dev/null || true; done; wait 2>/dev/null || true; rm -rf "$work"; }
trap cleanup EXIT
port=$((20000 + RANDOM % 20000)); uport=$((port + 1))
"$CADDY" adapt --config Caddyfile --adapter caddyfile > "$work/adapted.json" 2>/dev/null || { echo "ПРОВАЛ: caddy adapt не разобрал ops/Caddyfile"; exit 1; }
python3 -I - "$work/adapted.json" "$work/run.json" "$port" "$uport" <<'PY'
import json, sys
src, dst, port, uport = sys.argv[1:5]
cfg = json.load(open(src))
logs = cfg["logging"]["logs"]
names = [n for n, l in logs.items() if l.get("writer", {}).get("output") == "net"]
assert len(names) == 1, "в Caddyfile должен быть ровно один журнал с выводом net, найдено %r" % names
name = names[0]
w = logs[name]["writer"]
assert w["address"] == "udp/127.0.0.1:9124", "журнал роботов не на udp/127.0.0.1:9124: %r" % w["address"]
assert w.get("soft_start") is True, "без soft_start Caddy не запустится, если адрес журнала недоступен"
enc = logs[name]["encoder"]
assert enc["format"] == "filter" and enc["wrap"]["format"] == "json", "формат журнала роботов: filter поверх json"
assert "request>uri" in enc["fields"], "строка запроса должна срезаться в Caddy до отправки"
w["address"] = "udp/127.0.0.1:" + uport
servers = cfg["apps"]["http"]["servers"]
main = [s for s in servers.values() if (s.get("logs") or {}).get("default_logger_name") == name]
assert len(main) == 1, "журнал роботов должен быть журналом по умолчанию ровно одного сервера"
skip = set(main[0]["logs"].get("skip_hosts", []))
assert {"echo-ai.tech", "app.echo-ai.tech", "api.echo-ai.tech"} <= skip, "наши сайты не исключены из журнала роботов: %r" % skip

def find(o):
    """Первый маршрут, в handle которого стоит vars с log_skip (маршрут блогов)."""
    if isinstance(o, dict):
        if any(isinstance(h, dict) and h.get("handler") == "vars" and h.get("log_skip") for h in o.get("handle", [])):
            return o
        for v in o.values():
            r = find(v)
            if r:
                return r
    elif isinstance(o, list):
        for v in o:
            r = find(v)
            if r:
                return r
    return None

route = find(main[0]["routes"])
assert route and route.get("match"), "нет маршрута с log_skip и условием (запросы людей писались бы в журнал)"
json.dump({
    "admin": {"disabled": True},
    "logging": cfg["logging"],
    "apps": {"http": {"servers": {"t": {
        "listen": ["127.0.0.1:" + port],
        "logs": {"default_logger_name": name, "skip_hosts": sorted(skip)},
        "routes": [route, {"handle": [{"handler": "static_response", "status_code": 200, "body": "ok"}]}],
    }}}},
}, open(dst, "w"))
PY
listen() {  # прием датаграмм в файл $1 до сигнала
  python3 -I -c '
import socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("127.0.0.1", int(sys.argv[2])))
with open(sys.argv[1], "ab") as f:
    while True:
        d, _ = s.recvfrom(70000); f.write(d.rstrip(b"\n") + b"\n"); f.flush()
' "$1" "$uport" &
  lpid=$!
  sleep 0.5
}
"$CADDY" run --config "$work/run.json" > "$work/caddy.txt" 2>&1 &
pid=$!
for _ in $(seq 1 50); do curl -s -o /dev/null "http://127.0.0.1:$port/" && break; sleep 0.2; done
base=http://127.0.0.1:$port
mapfile -t bots < <(PYTHONPATH="$PWD/../app" python3 -c '
from echo_api import ai_bots
for b in ai_bots.CATALOG:
    for t in b.tokens:
        print(b.family + "\t" + "Mozilla/5.0 (compatible; " + t.title() + "/1.0; +https://example.com/bot)")')
(( ${#bots[@]} >= 20 )) || { echo "ошибка теста: перечень роботов из ai_bots.py пуст или неполон (${#bots[@]})"; exit 2; }
humans=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
        "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 YaBrowser/24.12 Mobile Safari/537.36"
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) YandexSearch/90.0 Mobile Safari/604.1"
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15")

# Фаза 1: служба работает
listen "$work/got1.jsonl"
n=0
for line in "${bots[@]}"; do
  curl -s -o /dev/null -A "${line#*$'\t'}" -H 'Host: blog.example.ru' "$base/statya-$n?utm=HUMANSECRET$n"; n=$((n + 1))
done
for ua in "${humans[@]}"; do curl -s -o /dev/null -A "$ua" -H 'Host: blog.example.ru' "$base/human-page"; done
curl -s -o /dev/null -A '' -H 'Host: blog.example.ru' "$base/human-noua"
curl -s -o /dev/null -A "${bots[0]#*$'\t'}" -H 'Host: api.echo-ai.tech' "$base/api-page"
sleep 1
kill "$lpid"; wait "$lpid" 2>/dev/null || true; lpid=''

# Фаза 2: служба остановлена (датаграммы некому принять), поток запросов роботов
for i in $(seq 1 120); do curl -s -o /dev/null -A "Mozilla/5.0 (compatible; GPTBot/1.2)" -H 'Host: blog.example.ru' "$base/down-$i"; done
seq 1 40 | xargs -P 20 -I{} curl -s -o /dev/null -A "Mozilla/5.0 (compatible; GPTBot/1.2)" -H 'Host: blog.example.ru' "$base/down-p{}"
# Фаза 3: служба снова работает: записи снова доходят
listen "$work/got3.jsonl"
curl -s -o /dev/null -A "Mozilla/5.0 (compatible; ClaudeBot/1.0)" -H 'Host: blog.example.ru' "$base/after-restart"
curl -s -o /dev/null -A "Mozilla/5.0 (compatible; ClaudeBot/1.0)" -H 'Host: blog.example.ru' "$base/after-restart"
sleep 1
kill "$lpid"; wait "$lpid" 2>/dev/null || true; lpid=''
kill "$pid"; wait "$pid" 2>/dev/null || true; pid=''

fails=0
bad() { echo "ПРОВАЛ: $1"; fails=$((fails + 1)); }
touch "$work/got1.jsonl" "$work/got3.jsonl"
got1=$(grep -c . "$work/got1.jsonl" || true)
(( got1 == ${#bots[@]} )) || bad "датаграмм $got1 вместо ${#bots[@]} (по одной на запрос робота)"
grep -q 'human' "$work/got1.jsonl" && bad "запрос человека попал в журнал роботов"
grep -q 'api-page' "$work/got1.jsonl" && bad "запрос к api.echo-ai.tech попал в журнал роботов"
grep -q 'HUMANSECRET\|utm=' "$work/got1.jsonl" && bad "строка запроса дошла до службы (фильтр uri в Caddyfile не сработал)"
grep -q '"remote_port"' "$work/got1.jsonl" && bad "remote_port не удален из записи"
grep -qi 'statya-\|down-\|after-restart\|human-\|HUMANSECRET\|bot/1\.' "$work/caddy.txt" && bad "запись журнала доступа попала в общий журнал Caddy (journald)"
got3=$(grep -c . "$work/got3.jsonl" || true)
(( got3 >= 1 )) || bad "после возврата службы записи не доходят ($got3)"
PYTHONPATH="$PWD/../app" python3 - "$work/got1.jsonl" "${bots[@]}" <<'PY' || bad "код службы не разобрал записи настоящего Caddy"
import sys
from echo_api import ai_bots
lines = open(sys.argv[1], "rb").read().splitlines()
want = sorted(b.split("\t")[0] for b in sys.argv[2:])
got = []
for raw in lines:
    v = ai_bots.parse_entry(raw)
    assert v is not None, "запись не разобрана: %r" % raw[:200]
    assert v.host == "blog.example.ru" and v.ip == "127.0.0.1", (v.host, v.ip)
    assert "?" not in v.path and "HUMANSECRET" not in v.path and v.path.startswith("/statya-"), v.path
    got.append(v.bot.family)
assert sorted(got) == want, (sorted(got), want)
PY
if (( fails )); then echo "--- общий журнал Caddy ---"; tail -n 20 "$work/caddy.txt"; exit 1; fi
echo "ok: журнал роботов на настоящем Caddy: $got1 роботов разобрано, люди и наши сайты не пишутся, общий журнал чист"
