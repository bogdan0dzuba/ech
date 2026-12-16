#!/usr/bin/env bash
# Проверка на настоящем Caddy: журнал доступа блогов для службы echo-ai-bots (Issue #611, решение 152 предв., docs/AI-BOTS.md).
# Берет из боевого ops/Caddyfile (caddy adapt) журнал роботов (вывод net UDP) и весь сервер :443 с блоком блогов
# (TLS снят, адрес журнала и каталог блогов заменены временными), поднимает Caddy на 127.0.0.1 и проверяет:
# 1) запрос каждого робота из перечня приходит одной датаграммой и разбирается кодом службы (app/echo_api/ai_bots.py:
#    parse_entry); строку запроса, заголовки, порт и TLS Caddy срезает до отправки;
# 2) запросы людей (обычные браузеры, Яндекс Браузер, приложение Яндекса, без строки агента) не пишутся никуда, и наши
#    сайты (api.) тоже;
# 3) записи журнала не попадают в общий журнал Caddy (journald). В коде Caddy (netwriter.go) любая ошибка записи
#    датаграммы (в том числе EMSGSIZE больше 65 507 байт) сбрасывает запись целиком в stderr; поэтому проверяются
#    запросы роботов с заголовком 16 КБ из байтов 0x80, путем, именем, методом и строкой агента предельной длины, дважды
#    за 10 секунд, при работающей и при остановленной службе (приемка PR 684, Б1);
# 4) служба остановлена, адрес держит сокет systemd (echo-ai-bots.socket: занят, никто не читает): поток запросов роботов
#    в 64 соединения не дает записей в общем журнале Caddy. Без держателя ядро отвечает отказом (ECONNREFUSED), и Caddy
#    при параллельных запросах пишет записи целиком в stderr (приемка PR 684 на 7844742); тест проверяет и это: тот же
#    поток без держателя обязан дать утечку, иначе поток слишком слаб и проверка 4 ничего не доказывает;
# 5) после возврата службы записи снова доходят.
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
mkdir -p "$work/blogs/blog.example.ru"
"$CADDY" adapt --config Caddyfile --adapter caddyfile > "$work/adapted.json" 2>/dev/null || { echo "ПРОВАЛ: caddy adapt не разобрал ops/Caddyfile"; exit 1; }
python3 -I - "$work/adapted.json" "$work/run.json" "$port" "$uport" "$work/blogs/" <<'PY'
import json, sys
src, dst, port, uport, blogs = sys.argv[1:6]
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
for f in ("request>headers", "request>uri", "request>host", "request>method", "ua", "px_x_forwarded_for"):
    assert f in enc["fields"], "нет фильтра %s: запись может не влезть в датаграмму" % f
w["address"] = "udp/127.0.0.1:" + uport
servers = cfg["apps"]["http"]["servers"]
main = [s for s in servers.values() if (s.get("logs") or {}).get("default_logger_name") == name]
assert len(main) == 1, "журнал роботов должен быть журналом по умолчанию ровно одного сервера"
srv = main[0]
skip = set(srv["logs"].get("skip_hosts", []))
assert {"echo-ai.tech", "app.echo-ai.tech", "api.echo-ai.tech"} <= skip, "наши сайты не исключены из журнала роботов: %r" % skip
srv.pop("tls_connection_policies", None)
srv["listen"] = ["127.0.0.1:" + port]
srv["automatic_https"] = {"disable": True}
text = json.dumps(srv).replace("/var/lib/echo-blogs/hosts/", blogs)
json.dump({"admin": {"disabled": True}, "logging": cfg["logging"],
           "apps": {"http": {"servers": {"t": json.loads(text)}}}}, open(dst, "w"))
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
mapfile -t bots < <(PYTHONPATH="$PWD/../app" python3 -c '
from echo_api import ai_bots
for b in ai_bots.CATALOG:
    for t in b.tokens:
        print(b.family + "\t" + "Mozilla/5.0 (compatible; " + t.title() + "/1.0; +https://example.com/bot)")')
(( ${#bots[@]} >= 20 )) || { echo "ошибка теста: перечень роботов из ai_bots.py пуст или неполон (${#bots[@]})"; exit 2; }
for i in $(seq 0 $(( ${#bots[@]} - 1 ))); do echo "статья $i" > "$work/blogs/blog.example.ru/statya-$i"; done
echo ok > "$work/blogs/blog.example.ru/index.html"
# 404.html есть в каждом блоге (site/lib/client-blog.mjs); без него Caddy пишет ошибку обработчика ошибок в общий журнал
echo "не найдено" > "$work/blogs/blog.example.ru/404.html"
"$CADDY" run --config "$work/run.json" > "$work/caddy.txt" 2>&1 &
pid=$!
base=http://127.0.0.1:$port
for _ in $(seq 1 50); do curl -s -o /dev/null -H 'Host: blog.example.ru' "$base/" && break; sleep 0.2; done
humans=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
        "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 YaBrowser/24.12 Mobile Safari/537.36"
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) YandexSearch/90.0 Mobile Safari/604.1"
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15")
# Запросы роботов предельного размера: сырой HTTP, чтобы послать байты 0x80, длинный метод и длинное имя.
attack() {
  python3 -I - "$port" <<'PY'
import socket, sys
port = int(sys.argv[1])
UA = b"Mozilla/5.0 (compatible; GPTBot/1.2)"
def req(method=b"GET", path=b"/statya-0", host=b"blog.example.ru", ua=UA, extra=b""):
    s = socket.create_connection(("127.0.0.1", port))
    s.sendall(method + b" " + path + b" HTTP/1.1\r\nHost: " + host + b"\r\nUser-Agent: " + ua + b"\r\n" + extra +
              b"Connection: close\r\n\r\n")
    try:
        s.recv(100)
    except OSError:
        pass
    s.close()
for _ in range(2):  # дважды за 10 секунд: вторая ошибка записи у Caddy идет в stderr без повторного соединения
    req(extra=b"X-Pad: " + b"\x80" * 16000 + b"\r\n")
    req(extra=b"X-Forwarded-For: " + b"\x80" * 15000 + b"\r\n")
    req(path=b"/" + b"\x80" * 15000)
    req(path=b"/statya-0?" + b"\x80" * 15000)
    req(path=b"/" + b"a" * 15000)  # допустимый длинный путь: 404, запись есть, путь срезан фильтром
    req(path=b"/statya-0?q=" + b"a" * 15000)  # допустимая длинная строка запроса
    req(host=b"blog." + b"\x80" * 15000 + b".ru")
    req(host=b"blog." + b"a" * 15000 + b".ru")  # допустимое длинное имя
    req(method=b"G" * 15000)
    req(ua=UA + b" " + b"\x80" * 470)  # чуть меньше предела 512 знаков: пишется
    req(ua=UA + b" " + b"x" * 600)  # длиннее предела: не пишется
PY
}

# Фаза 1: служба работает
listen "$work/got1.jsonl"
n=0
for line in "${bots[@]}"; do
  curl -s -o /dev/null -A "${line#*$'\t'}" -H 'Host: blog.example.ru' "$base/statya-$n?utm=HUMANSECRET$n"; n=$((n + 1))
done
for ua in "${humans[@]}"; do curl -s -o /dev/null -A "$ua" -H 'Host: blog.example.ru' "$base/statya-0"; done
for ua in "${humans[@]}"; do curl -s -o /dev/null -A "$ua" -H 'Host: blog.example.ru' "$base/human-404"; done
curl -s -o /dev/null -A '' -H 'Host: blog.example.ru' "$base/human-noua"
curl -s -o /dev/null -A "${bots[0]#*$'\t'}" -H 'Host: api.echo-ai.tech' "$base/api-page"
sleep 0.5
kill "$lpid"; wait "$lpid" 2>/dev/null || true; lpid=''
listen "$work/gotbig.jsonl"
attack
sleep 1
kill "$lpid"; wait "$lpid" 2>/dev/null || true; lpid=''

flood() {  # поток запросов робота в $1 соединений по $2 запроса
  python3 -I - "$port" "$1" "$2" <<'PY'
import socket, sys, threading
port, conns, n = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
def worker(k):
    for i in range(n):
        try:
            s = socket.create_connection(("127.0.0.1", port))
            s.sendall(b"GET /flood-%d-%d HTTP/1.1\r\nHost: blog.example.ru\r\nUser-Agent: Mozilla/5.0 (compatible; GPTBot/1.2)\r\n"
                      b"Connection: close\r\n\r\n" % (k, i))
            s.recv(100)
            s.close()
        except OSError:
            pass
ts = [threading.Thread(target=worker, args=(k,)) for k in range(conns)]
for t in ts:
    t.start()
for t in ts:
    t.join()
PY
}
holder() {  # держатель адреса как echo-ai-bots.socket: сокет занят, датаграммы никто не читает
  python3 -I -c '
import signal, socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("127.0.0.1", int(sys.argv[1]))); signal.pause()
' "$uport" &
  lpid=$!
  sleep 0.5
}

# Фаза 2: служба остановлена, адрес держит сокет (так на сервере): поток обычных и параллельных запросов, предельные
holder
for i in $(seq 1 120); do curl -s -o /dev/null -A "Mozilla/5.0 (compatible; GPTBot/1.2)" -H 'Host: blog.example.ru' "$base/down-$i"; done
flood 64 20
attack
sleep 1
kill "$lpid"; wait "$lpid" 2>/dev/null || true; lpid=''
held_end=$(wc -c < "$work/caddy.txt")
# Фаза 2б: без держателя (сокет systemd не поднят): тот же поток должен дать утечку, иначе проверка фазы 2 слаба.
# Только обычные запросы робота к тестовому пути, записи после held_end в проверку чистоты не входят.
flood 64 20
sleep 1
bare_end=$(wc -c < "$work/caddy.txt")
# Фаза 3: служба снова работает: записи снова доходят
listen "$work/got3.jsonl"
curl -s -o /dev/null -A "Mozilla/5.0 (compatible; ClaudeBot/1.0)" -H 'Host: blog.example.ru' "$base/after-restart"
curl -s -o /dev/null -A "Mozilla/5.0 (compatible; ClaudeBot/1.0)" -H 'Host: blog.example.ru' "$base/after-restart"
sleep 1
kill "$lpid"; wait "$lpid" 2>/dev/null || true; lpid=''
kill "$pid"; wait "$pid" 2>/dev/null || true; pid=''

fails=0
bad() { echo "ПРОВАЛ: $1"; fails=$((fails + 1)); }
touch "$work/got1.jsonl" "$work/gotbig.jsonl" "$work/got3.jsonl"
got1=$(grep -c . "$work/got1.jsonl" || true)
(( got1 == ${#bots[@]} )) || bad "датаграмм $got1 вместо ${#bots[@]} (по одной на запрос робота, люди не пишутся)"
grep -q 'human' "$work/got1.jsonl" && bad "запрос человека попал в журнал роботов"
grep -q 'api-page' "$work/got1.jsonl" && bad "запрос к api.echo-ai.tech попал в журнал роботов"
grep -q 'HUMANSECRET\|utm=' "$work/got1.jsonl" && bad "строка запроса дошла до службы"
grep -q '"remote_port"\|"headers"\|"tls"' "$work/got1.jsonl" && bad "заголовки, порт или TLS не удалены из записи"
gotbig=$(grep -c . "$work/gotbig.jsonl" || true)
# Ожидается 18 записей: 9 видов дважды. Имя из недопустимых байтов сервер Go отвергает до обработчиков Caddy (записи нет),
# строка агента длиннее 512 знаков не пишется (log_skip @long_ua). Метод 15 КБ Caddy отвергает до маршрутов: запись
# без строки агента со статусом 405 приходит службе и отбрасывается разбором (не GET и не HEAD).
(( gotbig == 18 )) || bad "записей предельного размера $gotbig вместо 18"
maxlen=$(awk '{ if (length($0) > m) m = length($0) } END { print m + 0 }' "$work/gotbig.jsonl")
(( maxlen <= 12000 )) || bad "запись предельного размера $maxlen знаков: граница записи не держится"
grep -q 'xxxxxxxxxx' "$work/gotbig.jsonl" && bad "строка агента длиннее 512 знаков попала в журнал"
# Общий журнал Caddy без отрезка фазы 2б (без держателя адреса утечка там ожидается и проверяется отдельно)
{ head -c "$held_end" "$work/caddy.txt"; tail -c +"$((bare_end + 1))" "$work/caddy.txt"; } > "$work/caddy-clean.txt"
grep -qi 'statya-\|down-\|flood-\|after-restart\|human-\|HUMANSECRET\|bot/1\.\|remote_ip\|GPTBot' "$work/caddy-clean.txt" && bad "запись журнала доступа попала в общий журнал Caddy (journald)"
leaked=$(tail -c +"$((held_end + 1))" "$work/caddy.txt" | head -c "$((bare_end - held_end))" | grep -c 'flood-' || true)
# Гонка в Caddy требует параллельного исполнения: на одном процессоре утечки нет и без держателя (проверено), там
# доказательная проверка невозможна и только сообщается.
cpus=$(nproc 2>/dev/null || echo 1)
if (( cpus < 2 )); then
  echo "внимание: один процессор, утечка без держателя не воспроизводится ($leaked записей): проверка силы потока пропущена"
else
  (( leaked > 0 )) || bad "без держателя адреса поток в 64 соединения не дал утечки в stderr Caddy: поток слишком слаб, проверка с держателем ничего не доказывает"
fi
got3=$(grep -c . "$work/got3.jsonl" || true)
(( got3 >= 1 )) || bad "после возврата службы записи не доходят ($got3)"
PYTHONPATH="$PWD/../app" python3 - "$work/got1.jsonl" "$work/gotbig.jsonl" "${bots[@]}" <<'PY' || bad "код службы не разобрал записи настоящего Caddy"
import sys
from echo_api import ai_bots
lines = open(sys.argv[1], "rb").read().splitlines()
want = sorted(b.split("\t")[0] for b in sys.argv[3:])
got = []
for raw in lines:
    v = ai_bots.parse_entry(raw)
    assert v is not None, "запись не разобрана: %r" % raw[:300]
    assert v.host == "blog.example.ru" and v.ip == "127.0.0.1" and not v.proxied, (v.host, v.ip, v.proxied)
    assert "?" not in v.path and "HUMANSECRET" not in v.path and v.path.startswith("/statya-"), v.path
    got.append(v.bot.family)
assert sorted(got) == want, (sorted(got), want)
big = [ai_bots.parse_entry(r) for r in open(sys.argv[2], "rb").read().splitlines()]
ok = [v for v in big if v is not None]
assert len(ok) >= 2 and all(len(v.path) <= ai_bots.MAX_PATH for v in ok), [v and v.path[:40] for v in big]
assert any(v.proxied for v in ok), "признак посредника (X-Forwarded-For) не дошел"
import json
for r in open(sys.argv[2], "rb").read().splitlines():
    e = json.loads(r); q = e.get("request", {})
    assert len(q.get("uri", "")) <= 400 and len(q.get("host", "")) <= 253 and len(q.get("method", "")) <= 10, \
        "поле записи длиннее предела фильтра: %r" % r[:200]
    assert len(e.get("ua", "")) <= 512 and all(e[k] in ("", "1") for k in e if k.startswith("px_")), r[:200]
    if e.get("status") not in (200, 304):
        assert ai_bots.parse_entry(r) is None, "запись с ошибкой не отброшена: %r" % r[:200]
PY
if (( fails )); then echo "--- общий журнал Caddy (без фазы 2б) ---"; tail -c 2000 "$work/caddy-clean.txt"; exit 1; fi
echo "ok: журнал роботов на настоящем Caddy: $got1 роботов разобрано, $gotbig записей предельного размера не больше $maxlen знаков, люди и наши сайты не пишутся, общий журнал чист (с держателем адреса); без держателя утечка видна ($leaked записей)"
