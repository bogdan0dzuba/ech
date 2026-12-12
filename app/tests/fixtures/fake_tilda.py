"""Поддельный редактор потока Тильды: локальный сервер с теми же подписями, что в LABELS драйвера. Это макет, не Тильда."""
import csv
import io
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = """<!doctype html><html><body>
<h1>Feed</h1>
<div id="posts">%(posts)s</div>
<a href="#" id="more">More</a>
<div id="menu" hidden><a href="#" id="imp">Import posts as CSV</a></div>
<div id="dlg" hidden>
  <input type="file" id="f"><button id="go">Import</button>
  <div id="map" hidden>
    %(selects)s
    %(start)s
  </div>
</div>
<div id="done" hidden>Import complete</div>
<script>
let text = "";
document.getElementById('more').onclick = e => { e.preventDefault(); document.getElementById('menu').hidden = false; };
document.getElementById('imp').onclick = e => { e.preventDefault(); document.getElementById('dlg').hidden = false; };
document.getElementById('f').onchange = async e => { text = await e.target.files[0].text(); };
document.getElementById('go').onclick = () => { document.getElementById('map').hidden = false; };
const st = document.getElementById('start');
if (st) st.onclick = async () => { await fetch('/write', {method: 'POST', body: text}); document.getElementById('done').hidden = false; };
</script></body></html>"""


class FakeTilda:
    def __init__(self):
        self.posts: list[tuple[str, str]] = []  # (id, slug)
        self.hide_start_button = False  # «интерфейс изменился»
        self.drop_write = False  # импорт «прошел», но записи нет
        self.logged_in = True
        self.login_path = "/login"  # куда уводит при выходе из сессии
        self.status = 200  # 503 и т.п. вместо страницы
        self.writes = 0
        self.fail_after_write = False  # ответ /write обрывается после записи
        self.set_cookie = True  # страницы выдают куки сессии; False: «вошли без куки»
        self.late_login_redirect = False  # страница потока скриптом уводит на вход через 50 мс (после проверки адреса)
        self.delay_s = 0.0  # страницы отвечают с задержкой (проверка общего предела времени)
        self.write_delay_s = 0.0  # запись «Начать запись данных» отвечает с задержкой после приема данных
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True  # зависший ответ не держит остановку макета
        self.url = f"http://127.0.0.1:{self._server.server_port}/feed?projectid=123"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self):
        self._server.shutdown()

    def add_post(self, slug):
        self.posts.append((f"p{len(self.posts) + 1:04d}", slug))

    def _handler(self):
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if outer.delay_s:
                    time.sleep(outer.delay_s)
                if not outer.logged_in and not self.path.startswith(outer.login_path):
                    self.send_response(302)
                    self.send_header("Location", outer.login_path)
                    self.end_headers()
                    return
                if self.path.startswith(outer.login_path):
                    body = b"login"
                else:
                    posts = "".join(f'<a href="/tpost/{i}-{s}">{s}</a>' for i, s in outer.posts)
                    cols = ("Title", "Descr", "Text", "Date", "Slug")
                    selects = "".join(
                        f'<select data-column="{c}"><option>Ignore</option>' + "".join(f"<option>{o}</option>" for o in cols)
                        + "</select>" for c in cols)
                    start = "" if outer.hide_start_button else '<button id="start">Start writing data</button>'
                    body = (PAGE % {"posts": posts, "selects": selects, "start": start}).encode()
                    if outer.late_login_redirect:
                        body += f"<script>setTimeout(()=>location='{outer.login_path}',50)</script>".encode()
                self.send_response(outer.status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                if outer.set_cookie:
                    self.send_header("Set-Cookie", "sid=fake-session; Path=/")  # вход «состоялся»: в сессии есть куки
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8").lstrip("﻿")
                outer.writes += 1
                if not outer.drop_write:
                    for row in csv.DictReader(io.StringIO(raw), delimiter=";"):
                        slug = row["Slug"]
                        if any(s == slug for _, s in outer.posts):
                            slug += "-2"  # Тильда при коллизии slug, по гипотезе, добавляет суффикс (не проверено)
                        outer.add_post(slug)
                if outer.write_delay_s:
                    time.sleep(outer.write_delay_s)
                if outer.fail_after_write:
                    self.connection.close()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"ok": True}).encode())

        return H
