#!/usr/bin/env bash
# Проверка на настоящем Caddy: перезапуск echo-api при смене версии не дает посетителю 502 (Issue 1206, раунд 14, п. 27).
# Берет боевой ops/Caddyfile (caddy adapt), оставляет сервер с api.echo-ai.tech, переносит его на обычный http на
# 127.0.0.1 и подменяет службу поддельной, которую останавливает и поднимает снова на том же порту.
# Проверяет: запросы, пришедшие во время перерыва (GET и POST с телом), дожидаются службы и получают 200; каждый POST
# выполнен ровно один раз; запрос, оборванный службой после получения, не повторяется (и GET, и по
# прежде открытому соединению, и когда служба упала и поднялась), кроме чтения /access-link и /health; службы нет дольше срока: 502.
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
crash, flaky = threading.Event(), threading.Event()


class Api(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with lock:
            seen.append((self.command, self.path, body))
        if self.path == "/crash" and crash.is_set():
            crash.clear()
            self.server.socket.close()    # новых соединений больше нет, как у погибшей службы
        drop = self.path in ("/drop", "/crash")
        if self.path == "/access-link" and flaky.is_set():
            flaky.clear()
            drop = True
        if drop:       # служба погибла, уже приняв запрос
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"" if self.command == "HEAD" else b"ok")

    do_GET = do_POST = do_HEAD = reply


class Server(http.server.ThreadingHTTPServer):
    request_queue_size = 256   # как у настоящей службы: ожидавшие приходят разом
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
    with concurrent.futures.ThreadPoolExecutor(30) as pool:
        jobs = []
        for i in range(8):
            jobs.append(pool.submit(ask, "GET", "/access-link?%d" % i))
            jobs.append(pool.submit(ask, "POST", "/access-link/status?%d" % i, b"body-%d" % i))
        for i in range(6):
            jobs.append(pool.submit(ask, "POST", "/api/admin/finance/imports?%d" % i, b"x" * 60000))
        jobs.append(pool.submit(ask, "POST", "/big", b"y" * 400000))
        time.sleep(GAP)
        check(not any(j.done() for j in jobs), "во время перерыва запросы ждут, а не получают 502")
        up_at = time.monotonic()
        service = start()
        got = [j.result() for j in jobs]
        late = time.monotonic() - up_at
    check(all(s == 200 for s, _ in got), "после запуска все получили 200: %s" % sorted({s for s, _ in got}))
    check(late < 2, "ответ сразу после запуска службы (%.1f с)" % late)
    posts = [(p, b) for m, p, b in seen if m == "POST"]
    gets = sorted(p for m, p, _ in seen if m == "GET" and p != "/health")
    check(gets == ["/access-link?%d" % i for i in range(8)], "каждый GET выполнен ровно один раз (%d)" % len(gets))
    want = [("/access-link/status?%d" % i, b"body-%d" % i) for i in range(8)] + [("/api/admin/finance/imports?%d" % i, b"x" * 60000) for i in range(6)] + [("/big", b"y" * 400000)]
    check(sorted(posts) == sorted(want), "каждый POST выполнен ровно один раз и с полным телом (%d)" % len(posts))
    for method, body in (("POST", b"once"), ("GET", None), ("HEAD", None)):
        ask("GET", "/health")          # прогрев: соединение со службой могло остаться открытым
        status, _ = ask(method, "/drop", body)
        drops = sum(1 for m, p, _ in seen if p == "/drop" and m == method)
        check(status == 502 and drops == 1, "%s, оборванный после получения: %s, выполнен %d раз" % (method, status, drops))
    # служба упала целиком во время запроса и поднялась через секунду
    ask("GET", "/health")
    crash.set()
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        job = pool.submit(ask, "GET", "/crash")
        time.sleep(1)
        service = start()
        status, _ = job.result()
    runs = sum(1 for _, p, _ in seen if p == "/crash")
    check(status == 502 and runs == 1, "GET, на котором служба упала: %s, выполнен %d раз" % (status, runs))
    # начальную страницу приглашения повторять безопасно: обрыв посетитель не видит
    flaky.set()
    status, _ = ask("GET", "/access-link")
    check(status == 200 and not flaky.is_set(), "страница приглашения после обрыва открылась: %s" % status)
    status, took = ask("GET", "/health", to=short_port)
    check(status == 502 and SHORT - 0.5 <= took < SHORT + 3, "службы нет дольше срока: %s через %.1f с" % (status, took))
finally:
    caddy.terminate()
    caddy.wait(10)
if bad:
    sys.exit("ПРОВАЛ: %d проверок" % bad)
print("перезапуск echo-api: запросы дожидаются службы, запись не повторяется")
PY
