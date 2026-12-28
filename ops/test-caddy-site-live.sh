#!/usr/bin/env bash
# Проверка на настоящем Caddy: страницы echo-ai.tech из /opt/echo/site-live, /version.txt и «нет релиза» из текущего
# релиза (решение 895, часть 5а). Берет боевой ops/Caddyfile (caddy adapt), оставляет сервер с echo-ai.tech, переносит его
# на обычный http на 127.0.0.1 и подменяет /opt/echo временным каталогом с релизом и сборкой.
# Проверяет: (1) site-live на сборке: страницы и 404.html сборки, /version.txt релиза, /site-version.txt сборки без кэша;
# (2) site-live на сайте релиза (current/site): страницы релиза; (3) релиза нет: «/» и /version.txt отвечают 503;
# (4) сборка есть, а релиза нет: 503, а не страницы сборки.
# Политика содержимого страниц (Issue #637) берется из csp.txt того же каталога, что и страницы, в том числе у 404.
# Запуск: CADDY=/путь/к/caddy ops/test-caddy-site-live.sh (без CADDY берется caddy из PATH). Права root не нужны.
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
root = os.path.join(work, "opt")
rel = "a" * 40
build = "a" * 40 + "-" + "b" * 40


def write(path, body):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(body)


write(f"{root}/releases/{rel}/site/index.html", "release index")
write(f"{root}/releases/{rel}/site/404.html", "release 404")
write(f"{root}/releases/{rel}/site/version.txt", rel + "\n")
write(f"{root}/releases/{rel}/site/csp.txt", "release policy")
write(f"{root}/site-builds/{build}/csp.txt", "build policy")
write(f"{root}/site-builds/{build}/index.html", "build index")
write(f"{root}/site-builds/{build}/404.html", "build 404")
write(f"{root}/site-builds/{build}/blog/stat-ya/index.html", "build post")
write(f"{root}/site-builds/{build}/site-version.txt", "code=%s\nblog=%s\n" % (rel, "b" * 40))

adapted = json.load(open(work + "/adapted.json"))
servers = adapted["apps"]["http"]["servers"]
site = [s for s in servers.values()
        if any(h == "echo-ai.tech" for r in s.get("routes", []) for m in r.get("match", []) for h in m.get("host", []))]
assert len(site) == 1, "в Caddyfile нет единственного сервера с echo-ai.tech"
text = json.dumps(site[0])
assert "/opt/echo/site-live" in text and "/opt/echo/current/site" in text, "у echo-ai.tech другие корни: проверка устарела"
server = json.loads(text.replace("/opt/echo/", root + "/"))
server.pop("logs", None)
server["routes"] = [r for r in server["routes"]
                    if any("echo-ai.tech" in m.get("host", []) for m in r.get("match", []))]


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


def link(target, name):
    tmp = os.path.join(root, ".tmp-link")
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(target, tmp)
    os.replace(tmp, os.path.join(root, name))


def unlink(name):
    p = os.path.join(root, name)
    if os.path.lexists(p):
        os.unlink(p)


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
        c.request("GET", path, headers={"Host": "echo-ai.tech", "Accept-Encoding": "identity"})
        r = c.getresponse()
        body = r.read().decode()
        c.close()
        # режим отчета ничего не запрещает: его значение помечаем, сравнение увидит подмену или лишний заголовок
        policy = "".join(v if k.lower() == "content-security-policy" else "отчет: " + v
                         for k, v in r.getheaders() if k.lower().startswith("content-security-policy"))
        return r.status, r.getheader("Cache-Control"), body, policy

    def case(name, path, want_status, want_body, want_cc="any", want_policy=None):
        global bad
        status, cc, body, policy = get(path)
        ok = status == want_status and (want_body is None or body.strip() == want_body) and (want_cc == "any" or cc == want_cc) \
            and (want_policy is None or policy == want_policy)
        print(("ok  " if ok else "ПРОВАЛ ") + "%s: %s -> %s %r, Cache-Control=%r, политика %r" % (name, path, status, body[:40], cc, policy))
        bad += 0 if ok else 1

    # 1. site-live на сборке со статьями
    link(f"{root}/releases/{rel}", "current")
    link(f"{root}/site-builds/{build}", "site-live")
    case("сборка: главная", "/", 200, "build index", want_policy="build policy")
    case("сборка: статья", "/blog/stat-ya/", 200, "build post")
    case("сборка: версия релиза", "/version.txt", 200, rel, "no-store")
    case("сборка: состав страниц", "/site-version.txt", 200, None, "no-store")
    case("сборка: 404 из сборки", "/net-takoj/", 404, "build 404", want_policy="build policy")
    # 2. site-live на сайте релиза без статей
    link(f"{root}/current/site", "site-live")
    case("релиз: главная", "/", 200, "release index", want_policy="release policy")
    case("релиз: статьи нет", "/blog/stat-ya/", 404, "release 404")
    case("релиз: версия", "/version.txt", 200, rel, "no-store")
    # 3. релиза нет
    unlink("current")
    case("нет релиза: главная", "/", 503, None, "no-store")
    case("нет релиза: версия", "/version.txt", 503, None, "no-store")
    # 4. сборка есть, релиза нет: страницы сборки не отдаются
    link(f"{root}/site-builds/{build}", "site-live")
    case("сборка без релиза: главная", "/", 503, None, "no-store")
    case("сборка без релиза: статья", "/blog/stat-ya/", 503, None, "no-store")
finally:
    caddy.terminate()
    caddy.wait(10)
if bad:
    sys.exit("ПРОВАЛ: %d проверок" % bad)
print("site-live: страницы из сборки или релиза, версия релиза и 503 без релиза сохранены")
PY
