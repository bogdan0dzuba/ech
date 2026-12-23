#!/usr/bin/env bash
# Проверка на настоящем Caddy: перезапуск echo-api при смене версии не дает посетителю 502 (Issue 1206, раунд 14, п. 27).
# Берет боевой ops/Caddyfile (caddy adapt), оставляет сервер с api.echo-ai.tech, переносит его на обычный http на
# 127.0.0.1 и подменяет службу поддельной, которую останавливает и поднимает снова на том же порту.
# Проверяет: запросы, пришедшие во время перерыва (GET и POST с телом), дожидаются службы и получают 200; каждый POST
# выполнен ровно один раз; запрос, оборванный службой после получения, не повторяется (и GET); тело больше предела
# request_buffers выполняется один раз целиком или получает 502; службы нет дольше срока: 502.
# Нужен Caddy 2.11 (на сервере 2.11.9): 2.10 тело при повторе теряет, и запись во время перерыва получает 502, как раньше.
# Запуск: CADDY=/путь/к/caddy ops/test-caddy-restart.sh (без CADDY берется caddy из PATH). Права root не нужны.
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
import concurrent.futures, http.client, http.server, json, os, socket, subprocess, sys, threading, time

work = sys.argv[1]
GAP = 6          # перерыв службы, с
SHORT = 2        # срок ожидания в проверке «службы нет», с (в боевой конфигурации 30)
servers = json.load(open(work + "/adapted.json"))["apps"]["http"]["servers"]
api = [s for s in servers.values()
       if any(h == "api.echo-ai.tech" for r in s.get("routes", []) for m in r.get("match", []) for h in m.get("host", []))]
assert len(api) == 1, "в Caddyfile нет единственного сервера с api.echo-ai.tech"
text = json.dumps(api[0])
WAIT = '"try_duration": %d' % (30 * 10**9)
assert text.count(WAIT) == 2, "у обоих маршрутов api.echo-ai.tech должен быть срок ожидания службы 30 с"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def config(source, port, up):
    server = json.loads(source.replace("127.0.0.1:8000", "127.0.0.1:%d" % up))
    server.pop("logs", None)
    server.pop("tls_connection_policies", None)
    server["listen"] = ["127.0.0.1:%d" % port]
    server["automatic_https"] = {"disable": True}
    return server


up_port, dead_port, port, short_port = free_port(), free_port(), free_port(), free_port()
seen, lock = [], threading.Lock()


class Api(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with lock:
            seen.append((self.command, self.path, body))
        if self.path == "/drop":       # служба погибла, уже приняв запрос
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.send_header("Connection", "close")   # остановленная служба не отвечает и по прежним соединениям
        self.end_headers()
        self.wfile.write(b"ok")

    do_GET = do_POST = reply


class Server(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def start():
    s = Server(("127.0.0.1", up_port), Api)
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    return s


def ask(method, path, body=None, to=None):
    t = time.monotonic()
    c = http.client.HTTPConnection("127.0.0.1", to or port, timeout=40)
    c.request(method, path, body=body, headers={"Host": "api.echo-ai.tech"})
    r = c.getresponse()
    r.read()
    c.close()
    return r.status, time.monotonic() - t


json.dump({"admin": {"disabled": True}, "apps": {"http": {"servers": {
    "t": config(text, port, up_port),
    "dead": config(text.replace(WAIT, '"try_duration": %d' % (SHORT * 10**9)), short_port, dead_port)}}}}, open(work + "/run.json", "w"))
caddy = subprocess.Popen([os.environ["CADDY"], "run", "--config", work + "/run.json"],
                         stdout=subprocess.DEVNULL, stderr=open(work + "/caddy.log", "w"))
bad = 0


def check(ok, name):
    global bad
    print(("ok  " if ok else "ПРОВАЛ ") + name)
    bad += 0 if ok else 1


try:
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    else:
        sys.exit("ПРОВАЛ: Caddy не запустился\n" + open(work + "/caddy.log").read()[-2000:])
    service = start()
    check(ask("GET", "/health")[0] == 200, "до перезапуска: 200")
    service.shutdown()
    service.server_close()
    with concurrent.futures.ThreadPoolExecutor(20) as pool:
        jobs = []
        for i in range(8):
            jobs.append(pool.submit(ask, "GET", "/access-link?%d" % i))
            jobs.append(pool.submit(ask, "POST", "/access-link/status?%d" % i, b"body-%d" % i))
        jobs.append(pool.submit(ask, "POST", "/api/admin/finance/imports", b"x" * 100000))
        big = pool.submit(ask, "POST", "/big", b"y" * 400000)
        time.sleep(GAP)
        check(not any(j.done() for j in jobs), "во время перерыва запросы ждут, а не получают 502")
        up_at = time.monotonic()
        service = start()
        got = [j.result() for j in jobs]
        big = big.result()[0]
        late = time.monotonic() - up_at
    check(all(s == 200 for s, _ in got), "после запуска все получили 200: %s" % sorted({s for s, _ in got}))
    check(late < 2, "ответ сразу после запуска службы (%.1f с)" % late)
    posts = [(p, b) for m, p, b in seen if m == "POST" and p != "/big"]
    bigs = [b for _, p, b in seen if p == "/big"]
    # больше предела request_buffers: либо выполнен один раз целиком, либо честный 502, но не обрезанная запись
    check((big, bigs) == (200, [b"y" * 400000]) or (big == 502 and b"y" * 400000 not in bigs),
          "тело больше предела: %s, до службы дошло %s" % (big, [len(b) for b in bigs]))
    gets = sorted(p for m, p, _ in seen if m == "GET" and p != "/health")
    check(gets == ["/access-link?%d" % i for i in range(8)], "каждый GET выполнен ровно один раз (%d)" % len(gets))
    want = [("/access-link/status?%d" % i, b"body-%d" % i) for i in range(8)] + [("/api/admin/finance/imports", b"x" * 100000)]
    check(sorted(posts) == sorted(want), "каждый POST выполнен ровно один раз и с полным телом (%d)" % len(posts))
    for method, body in (("POST", b"once"), ("GET", None)):
        status, _ = ask(method, "/drop", body)
        drops = sum(1 for m, p, _ in seen if p == "/drop" and m == method)
        check(status == 502 and drops == 1, "%s, оборванный после получения: %s, выполнен %d раз" % (method, status, drops))
    status, took = ask("GET", "/health", to=short_port)
    check(status == 502 and SHORT - 0.5 <= took < SHORT + 3, "службы нет дольше срока: %s через %.1f с" % (status, took))
finally:
    caddy.terminate()
    caddy.wait(10)
if bad:
    sys.exit("ПРОВАЛ: %d проверок" % bad)
print("перезапуск echo-api: запросы дожидаются службы, запись не повторяется")
PY
