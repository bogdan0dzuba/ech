#!/usr/bin/env bash
# Проверка на настоящем Caddy: кэш кабинета app.echo-ai.tech после выката (решение 939).
# Берет боевой ops/Caddyfile (caddy adapt), оставляет сервер с app.echo-ai.tech, переносит его на обычный http на
# 127.0.0.1 (без сертификатов) и подменяет каталог релиза временным с index.html, version.txt и файлом в /assets/.
# Проверяет: index.html (по корню и по адресу экрана через try_files) и version.txt отдаются с Cache-Control: no-cache,
# то есть браузер сверяет их с сервером и после выката берет новый кабинет; файлы /assets/ (имя с хэшем) этого
# заголовка не получают; ответы кабинета те же (200, содержимое файла).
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
files = {"index.html": "<!doctype html><title>cabinet</title>", "version.txt": "a" * 40 + "\n",
         "assets/index-abc123.js": "console.log(1)"}
for name, body in files.items():
    with open(os.path.join(web, name), "w") as f:
        f.write(body)

adapted = json.load(open(work + "/adapted.json"))
servers = adapted["apps"]["http"]["servers"]
app = [s for s in servers.values()
       if any(h == "app.echo-ai.tech" for r in s.get("routes", []) for m in r.get("match", []) for h in m.get("host", []))]
assert len(app) == 1, "в Caddyfile нет единственного сервера с app.echo-ai.tech"
text = json.dumps(app[0])
assert "/opt/echo/current/web" in text, "у app.echo-ai.tech другой корень: проверка устарела"
server = json.loads(text.replace("/opt/echo/current/web", web))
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
        return r.status, r.getheader("Cache-Control"), body

    def case(name, path, want_cc, want_body):
        global bad
        status, cc, body = get(path)
        ok = status == 200 and cc == want_cc and body == want_body
        print(("ok  " if ok else "ПРОВАЛ ") + "%s: %s -> %s, Cache-Control=%r" % (name, path, status, cc))
        bad += 0 if ok else 1

    case("корень", "/", "no-cache", files["index.html"])
    case("экран кабинета", "/analytics", "no-cache", files["index.html"])
    case("index.html", "/index.html", "no-cache", files["index.html"])
    case("версия", "/version.txt", "no-cache", files["version.txt"])
    case("файл сборки", "/assets/index-abc123.js", None, files["assets/index-abc123.js"])
finally:
    caddy.terminate()
    caddy.wait(10)
if bad:
    sys.exit("ПРОВАЛ: %d проверок" % bad)
print("кэш кабинета: index.html и version.txt сверяются с сервером, файлы /assets/ без изменений")
PY
