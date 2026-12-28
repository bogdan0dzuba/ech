#!/usr/bin/env bash
# Проверка на настоящем Caddy: кэш кабинета app.echo-ai.tech после выката (решение 939).
# Берет боевой ops/Caddyfile (caddy adapt), оставляет сервер с app.echo-ai.tech, переносит его на обычный http на
# 127.0.0.1 (без сертификатов) и подменяет каталог релиза временным с index.html, version.txt и файлом в /assets/.
# Проверяет: index.html (по корню и по адресу экрана через try_files) и version.txt отдаются с Cache-Control: no-cache,
# то есть браузер сверяет их с сервером и после выката берет новый кабинет; файлы /assets/ (имя с хэшем) этого
# заголовка не получают; ответы кабинета те же (200, содержимое файла).
# Файлы прежних версий (Issue 1206, раунд 14, п. 28): файл /assets/ из хранимого релиза отдается как есть; файла нет ни в
# одном релизе: 404 без кэша, а не index.html с кодом 200; недокачанные каталоги, другие файлы релиза и выход из assets закрыты.
# Политика содержимого страниц (Issue #637): заголовок равен csp.txt релиза на каждом ответе; файла нет: страница работает.
# Запуск: CADDY=/путь/к/caddy ops/test-caddy-cache.sh (без CADDY берется caddy из PATH). Права root не нужны.
set -Eeuo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
CADDY=${CADDY:-caddy}
command -v "$CADDY" >/dev/null || { echo "нет caddy (укажите CADDY=/путь/к/caddy)"; exit 2; }
command -v python3 >/dev/null || { echo "нужен python3"; exit 2; }
work=$(mktemp -d)
cleanup() { rm -rf "$work"; }
trap cleanup EXIT
"$CADDY" adapt --config Caddyfile --adapter caddyfile > "$work/adapted.json" 2>/dev/null || { echo "ПРОВАЛ: caddy adapt не разобрал ops/Caddyfile"; exit 1; }
CADDY="$CADDY" python3 -I - "$work" <<'PY'
import http.client, json, os, socket, subprocess, sys, time

work = sys.argv[1]
web = os.path.join(work, "web")
os.makedirs(os.path.join(web, "assets"))
POLICY = "default-src 'self'; script-src 'self' 'sha256-aaa='"
HEADER = "Content-Security-Policy-Report-Only"
files = {"csp.txt": POLICY, "index.html": "<!doctype html><title>cabinet</title>", "version.txt": "a" * 40 + "\n",
         "assets/index-abc123.js": "console.log(1)"}
for name, body in files.items():
    with open(os.path.join(web, name), "w") as f:
        f.write(body)

releases = os.path.join(work, "releases")
OLD = {"b" * 40 + "/web/assets/index-old111.js": "console.log('old')",
       "c" * 40 + "/web/assets/style-old222.css": "body{}",
       "c" * 40 + "/web/assets/index-abc123.js": "console.log('другой релиз')",
       "d" * 40 + ".tmp/web/assets/index-partial.js": "conso",
       "e" * 40 + ".up-0123456789ab/web/assets/index-up.js": "conso",
       "b" * 40 + "/web/index.html": "<title>old</title>",
       "b" * 40 + "/web/assets/sub/deep.js": "deep",
       "b" * 40 + "/api/requirements.lock": "lock"}
for name, body in OLD.items():
    os.makedirs(os.path.dirname(os.path.join(releases, name)), exist_ok=True)
    with open(os.path.join(releases, name), "w") as f:
        f.write(body)

adapted = json.load(open(work + "/adapted.json"))
servers = adapted["apps"]["http"]["servers"]
app = [s for s in servers.values()
       if any(h == "app.echo-ai.tech" for r in s.get("routes", []) for m in r.get("match", []) for h in m.get("host", []))]
assert len(app) == 1, "в Caddyfile нет единственного сервера с app.echo-ai.tech"
text = json.dumps(app[0])
assert "/opt/echo/current/web" in text, "у app.echo-ai.tech другой корень: проверка устарела"
assert "/opt/echo/releases" in text, "у app.echo-ai.tech нет файлов прежних релизов"
server = json.loads(text.replace("/opt/echo/current/web", web).replace("/opt/echo/releases", releases))
server.pop("logs", None)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


port = free_port()
server["listen"] = ["127.0.0.1:%d" % port]
server.pop("tls_connection_policies", None)
server["automatic_https"] = {"disable": True}
json.dump({"admin": {"disabled": True}, "apps": {"http": {"servers": {"t": server}}}}, open(work + "/run.json", "w"))
caddy = subprocess.Popen([os.environ["CADDY"], "run", "--config", work + "/run.json"],
                         stdout=subprocess.DEVNULL, stderr=open(work + "/caddy.log", "w"))
bad = 0
policies = {}
try:
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    else:
        sys.exit("ПРОВАЛ: Caddy не запустился\n" + open(work + "/caddy.log").read()[-2000:])

    def get(path):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("GET", path, headers={"Host": "app.echo-ai.tech", "Accept-Encoding": "identity"})
        r = c.getresponse()
        body = r.read().decode()
        c.close()
        # второго заголовка политики быть не должно: действующая рядом с отчетом включилась бы молча
        policies[path] = r.getheader(HEADER) if r.getheader("Content-Security-Policy") is None else "лишняя действующая политика"
        return r.status, r.getheader("Cache-Control"), body, r.getheader("Content-Type") or ""

    def case(name, path, want_cc, want_body, want_status=200, want_type=""):
        global bad
        status, cc, body, ctype = get(path)
        ok = status == want_status and cc == want_cc and body == want_body and want_type in ctype
        print(("ok  " if ok else "ПРОВАЛ ") + "%s: %s -> %s, Cache-Control=%r" % (name, path, status, cc))
        bad += 0 if ok else 1

    case("корень", "/", "no-cache", files["index.html"])
    case("экран кабинета", "/analytics", "no-cache", files["index.html"])
    case("index.html", "/index.html", "no-cache", files["index.html"])
    case("версия", "/version.txt", "no-cache", files["version.txt"])
    case("файл сборки", "/assets/index-abc123.js", None, files["assets/index-abc123.js"])
    case("код прежнего релиза", "/assets/index-old111.js", None, "console.log('old')", want_type="javascript")
    case("стили прежнего релиза", "/assets/style-old222.css?v=1", None, "body{}", want_type="text/css")
    for name, path in (("файла нет ни в одном релизе", "/assets/index-none.js"), ("недокачанный релиз", "/assets/index-partial.js"),
                       ("куски загрузки", "/assets/index-up.js"), ("шаблон в имени", "/assets/index-*.js"),
                       ("шаблон, закодирован", "/assets/index-old11%3F.js"), ("каталог", "/assets/"),
                       ("вложенный путь", "/assets/sub/deep.js"), ("имя с точки", "/assets/.hidden")):
        case(name, path, "no-store", "", 404)
    # выход из assets: путь сворачивается, ответ как у обычного адреса кабинета, файлов прежнего релиза нет
    for path in ("/assets/../../api/requirements.lock", "/assets/%2e%2e/%2e%2e/api/requirements.lock", "/assets/..%2findex.html", "/api/requirements.lock"):
        status, _, body, _ = get(path)
        ok = "lock" not in body and "<title>old" not in body
        print(("ok  " if ok else "ПРОВАЛ ") + "выход из assets: %s -> %s" % (path, status))
        bad += 0 if ok else 1
    wrong = sorted(path for path, value in policies.items() if value != POLICY)
    print("ПРОВАЛ политика страниц не из csp.txt: %s" % wrong if wrong else "ok  политика страниц: %d ответов" % len(policies))
    bad += 1 if wrong or not policies else 0
    os.unlink(os.path.join(web, "csp.txt"))
    case("нет файла политики", "/", "no-cache", files["index.html"])
    print("%s без файла заголовок пустой: %r" % ("ПРОВАЛ" if policies["/"] else "ok ", policies["/"]))
    bad += 1 if policies["/"] else 0
finally:
    caddy.terminate()
    caddy.wait(10)
if bad:
    sys.exit("ПРОВАЛ: %d проверок" % bad)
print("кэш кабинета: index.html и version.txt сверяются с сервером, файлы /assets/ берутся из хранимых релизов, иначе 404")
PY
