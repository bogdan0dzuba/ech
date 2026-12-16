#!/usr/bin/env bash
# Проверка на настоящем Caddy: предел размера тела запроса к api.echo-ai.tech (находка A2-02, решение 135).
# Берет боевой ops/Caddyfile (caddy adapt), оставляет в нем только сервер с блоком api.echo-ai.tech, переносит его на
# обычный http на 127.0.0.1 (без сертификатов) и подменяет службу на поддельную, которая считает прочитанные байты.
# Проверяет: тело до предела проходит к службе целиком; больше предела получает 413 и до службы не доходит (по
# Content-Length и по частям служба получает не больше предела: Caddy 2.10 не отказывает заранее, а передает тело до
# предела и обрывает запрос к службе, клиенту уходит 413; сам Caddy тело сверх предела не копит); у загрузки выписки предел выше, у других маршрутов общий;
# срок чтения запроса (read_body) в боевой конфигурации задан.
# Запуск: CADDY=/путь/к/caddy ops/test-caddy-body.sh (без CADDY берется caddy из PATH). Права root не нужны.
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
import http.client, http.server, json, os, socket, subprocess, sys, threading, time

work = sys.argv[1]
MIB = 1024 * 1024
adapted = json.load(open(work + "/adapted.json"))
servers = adapted["apps"]["http"]["servers"]
api = [s for s in servers.values()
       if any(h == "api.echo-ai.tech" for r in s.get("routes", []) for m in r.get("match", []) for h in m.get("host", []))]
assert len(api) == 1, "в Caddyfile нет единственного сервера с api.echo-ai.tech"
server = api[0]
assert server.get("read_timeout") == 60 * 10**9, "срок чтения запроса (read_body 60s) в Caddyfile не задан"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


up_port, port = free_port(), free_port()
posts = []  # (метод, путь, прочитано байт, закончил ли чтение): по записи на каждый запрос, дошедший до службы


class Upstream(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def do_POST(self):
        n, done = 0, False
        try:
            if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                while True:
                    size = int(self.rfile.readline().split(b";")[0], 16)
                    if size == 0:
                        self.rfile.readline()
                        break
                    n += len(self.rfile.read(size))
                    self.rfile.readline()
            else:
                left = int(self.headers.get("Content-Length", "0"))
                while left > 0:
                    chunk = self.rfile.read(min(65536, left))
                    if not chunk:
                        break
                    n += len(chunk)
                    left -= len(chunk)
            done = True
        except (ValueError, OSError):
            pass
        posts.append((self.command, self.path, n, done))
        body = json.dumps({"read": n}).encode()
        try:
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass

    do_PUT = do_POST


httpd = http.server.ThreadingHTTPServer(("127.0.0.1", up_port), Upstream)
threading.Thread(target=httpd.serve_forever, daemon=True).start()

text = json.dumps(server).replace("127.0.0.1:8000", "127.0.0.1:%d" % up_port)
assert "127.0.0.1:%d" % up_port in text, "в блоке api нет прокси на 127.0.0.1:8000"
server = json.loads(text)
server["listen"] = ["127.0.0.1:%d" % port]
server.pop("tls_connection_policies", None)
server["automatic_https"] = {"disable": True}
json.dump({"admin": {"disabled": True}, "apps": {"http": {"servers": {"t": server}}}}, open(work + "/run.json", "w"))
caddy = subprocess.Popen([os.environ["CADDY"], "run", "--config", work + "/run.json"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
fails = []


def bad(msg):
    fails.append(msg)
    print("ПРОВАЛ: " + msg)


def send(method, path, size, chunked=False, ctype="application/json"):
    """Отправляет тело из `size` байт; возвращает (статус или None, сколько байт ушло). Обрыв после ответа 413 допустим."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=20)
    head = "%s %s HTTP/1.1\r\nHost: api.echo-ai.tech\r\nContent-Type: %s\r\nConnection: close\r\n" % (method, path, ctype)
    head += "Transfer-Encoding: chunked\r\n\r\n" if chunked else "Content-Length: %d\r\n\r\n" % size
    sent = 0
    block = b"x" * 65536
    try:
        sock.sendall(head.encode())
        while sent < size:
            piece = block[:min(len(block), size - sent)]
            sock.sendall((b"%x\r\n" % len(piece) + piece + b"\r\n") if chunked else piece)
            sent += len(piece)
        if chunked:
            sock.sendall(b"0\r\n\r\n")
    except OSError:
        pass  # Caddy ответил 413 и закрыл соединение раньше, чем тело отправлено
    status = None
    try:
        data = b""
        while b"\r\n" not in data:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
        if data.startswith(b"HTTP/1.1 "):
            status = int(data.split(b" ")[1])
    except OSError:
        pass
    sock.close()
    return status, sent


try:
    for _ in range(100):
        try:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            c.request("GET", "/health", headers={"Host": "api.echo-ai.tech"})
            if c.getresponse().status == 200:
                break
        except OSError:
            time.sleep(0.2)
    else:
        bad("временный Caddy не отвечает")
        raise SystemExit(1)
    time.sleep(1)  # первая проверка здоровья службы: до нее Caddy отвечает 503

    def case(name, method, path, size, want, chunked=False, upstream_max=None):
        before = len(posts)
        status, sent = send(method, path, size, chunked)
        time.sleep(0.3)
        got = posts[before:]
        reached = max([g[2] for g in got], default=0)
        ok = status == want
        if want == 200:
            ok = ok and len(got) == 1 and got[0][3] and got[0][2] == size
        if upstream_max is not None:
            ok = ok and reached <= upstream_max
        print("%s: %s %s %s байт%s -> %s (служба получила %d байт)%s" % (
            "ok" if ok else "ПРОВАЛ", method, path, size, " по частям" if chunked else "", status, reached,
            "" if ok else ", ждали %s" % want))
        if not ok:
            fails.append(name)

    case("small", "POST", "/public/audit", 100 * 1024, 200)
    case("at-limit", "POST", "/auth/email/start", MIB, 200)
    case("over-limit", "POST", "/public/audit", MIB + 1, 413, upstream_max=MIB)
    case("over-limit-big", "POST", "/public/audit", 200 * MIB, 413, upstream_max=MIB)
    case("over-limit-chunked", "POST", "/auth/email/start", 20 * MIB, 413, chunked=True, upstream_max=MIB)
    case("put-over", "PUT", "/api/connections/wordpress", 2 * MIB, 413, upstream_max=MIB)
    case("statement-5", "POST", "/api/admin/finance/imports", 5 * MIB, 200)
    case("statement-12", "POST", "/api/admin/finance/imports", 12 * MIB, 200)
    case("statement-over", "POST", "/api/admin/finance/imports", 12 * MIB + 1, 413, upstream_max=12 * MIB)
    case("statement-chunked-over", "POST", "/api/admin/finance/imports", 40 * MIB, 413, chunked=True, upstream_max=12 * MIB)
    case("statement-other-method", "PUT", "/api/admin/finance/imports", 2 * MIB, 413, upstream_max=MIB)
    case("statement-neighbour", "POST", "/api/admin/finance/imports/x/confirm", 2 * MIB, 413, upstream_max=MIB)
finally:
    caddy.terminate()
    caddy.wait(timeout=20)
    httpd.shutdown()

if fails:
    print("провалены проверки: " + ", ".join(fails))
    sys.exit(1)
print("ok: предел тела запроса к api.echo-ai.tech работает на настоящем Caddy")
PY
