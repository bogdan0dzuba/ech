"""Срок вызова WordPress держится на настоящем сокете: сайт, который отвечает по капле, молчит или не принимает данные,
не растягивает проверку (Issue #341). Сайт здесь это локальный сервер, наружу запросов нет."""
import contextlib
import socket
import threading
import time

import httpcore
import httpx
import pytest
from test_publishing_wordpress import FakeWordPress, art, resolve_public

from echo_api import wp_credentials as wpc
from echo_api.publishing import wordpress
from echo_api.publishing.base import Unknown
from echo_api.publishing.wordpress import EditError, WordPressAdapter, WordPressCredentials

SECRET = b"S" * 32
LIMIT = 0.8  # срок вызова в этих тестах
SPARE = 1.5  # запас занятой машины CI
PAUSE = 0.1
HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 4000\r\n\r\n"


@contextlib.contextmanager
def site(talk):
    """Сервер на localhost: каждое соединение получает talk(conn). Возвращает адрес и список соединений."""
    stop, seen = threading.Event(), []

    def serve(conn):
        with conn, contextlib.suppress(OSError):
            talk(conn, stop)

    def accept():
        while not stop.is_set():
            try:
                conn, _ = server.accept()
            except OSError:
                return
            seen.append(conn)
            threading.Thread(target=serve, args=(conn,), daemon=True).start()
    with socket.create_server(("127.0.0.1", 0)) as server:
        threading.Thread(target=accept, daemon=True).start()
        try:
            yield "127.0.0.1:%d" % server.getsockname()[1], seen
        finally:
            stop.set()
            server.shutdown(socket.SHUT_RDWR)


def drip(data):
    def talk(conn, stop):
        conn.recv(65536)
        for n in range(len(data)):
            if stop.wait(PAUSE):
                return
            conn.sendall(data[n:n + 1])
    return talk


def drip_body(conn, stop):
    conn.recv(65536)
    conn.sendall(HEAD)
    while not stop.wait(PAUSE):
        conn.sendall(b" ")


def silent(conn, stop):
    stop.wait(30)


def adapter(address, scheme="http"):
    creds = WordPressCredentials("%s://%s" % (scheme, address), "echo-ai", "x" * 24)
    return WordPressAdapter(creds, marker_secret=SECRET, allow_local=True)


@contextlib.contextmanager
def in_time(limit=LIMIT):
    began = time.monotonic()
    yield
    assert time.monotonic() - began < limit + SPARE


@pytest.mark.parametrize("scheme,talk", [("http", drip(HEAD * 9)), ("http", drip_body), ("http", silent),
                                         ("https", silent),
                                         ("https", drip(b"\x16\x03\x03\x0f\xff" + b"x" * 4000))],
                         ids=["headers", "body", "no answer", "no handshake", "slow handshake"])
def test_slow_site_is_left_when_the_time_is_over(scheme, talk):
    with site(talk) as (address, seen), adapter(address, scheme) as ad, in_time():
        report = ad.check_access(deadline=ad.deadline_in(LIMIT))
        assert (report.ok, report.problem) == (False, "network") and seen


def test_whole_check_of_the_cabinet_fits_the_deadline(monkeypatch):
    """Первый вызов отвечает сразу, следующие по капле: срок один на все."""
    me = b'{"capabilities": {"publish_posts": true}}'
    count = []

    def talk(conn, stop):
        while conn.recv(65536):
            count.append(1)
            if len(count) > 1:
                return drip_body(conn, stop)
            conn.sendall(HEAD.replace(b"4000", b"%d" % len(me)) + me)
    monkeypatch.setattr(wpc, "CABINET_DEADLINE", LIMIT)
    creds = WordPressCredentials("https://client.example", "a", "b")
    with site(talk) as (address, _), in_time():
        result = wpc.Checker(lambda c: adapter(address)).check("клиент", creds)
    assert result.problem is None and len(count) == 2  # права прочитали, на остальное срока не осталось


def test_site_that_does_not_take_the_upload():
    """Отправка тоже в сроке: сайт берет данные по капле. Запрос мог дойти, поэтому исход неизвестен."""
    def talk(conn, stop):
        while not stop.wait(PAUSE):
            conn.recv(20_000)
    with site(talk) as (address, _), adapter(address) as ad, in_time():
        ad._plain = False
        with pytest.raises(EditError) as e:
            ad.update_post(5, "title", "ы" * 20_000_000, deadline=ad.deadline_in(LIMIT))
    assert (e.value.code, e.value.sent) == ("no_reply", True)


def test_publisher_gets_unknown_not_a_failure(monkeypatch):
    monkeypatch.setattr(wordpress, "TOTAL_DEADLINE", LIMIT)
    with site(drip_body) as (address, _), adapter(address) as ad, in_time():
        ad._plain = False
        with pytest.raises(Unknown):
            ad.publish(art())


def test_quick_answers_after_a_slow_one_reuse_the_connection():
    """Срок прошлого вызова не остается на живом соединении."""
    body = b"[]"

    def talk(conn, stop):
        while conn.recv(65536):
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n" + body)
    with site(talk) as (address, seen), adapter(address) as ad:
        assert ad.find_posts("x", deadline=ad.deadline_in(LIMIT)) == []
        time.sleep(LIMIT + 0.1)
        assert ad.find_posts("x", deadline=ad.deadline_in(LIMIT)) == [] and len(seen) == 1


def test_every_step_of_the_connection_gets_only_what_is_left():
    """Соединение, рукопожатие и каждая часть отправки по секунде: срок у следующего шага на секунду меньше."""
    class Net:
        now, given = 0.0, []

        def step(self, timeout):
            self.given.append(timeout)
            self.now += 1

        def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            self.step(timeout)
            return self

        def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            self.step(timeout)
            return self

        def write(self, buffer, timeout=None):
            self.step(timeout)

        def read(self, max_bytes, timeout=None):
            self.step(timeout)
            return b""
    net = Net()
    wire = wordpress._Wire(lambda: net.now)
    wire._net, wire.until = net, 6.5
    stream = wire.connect_tcp("client.example", 443, timeout=60).start_tls(None, timeout=60)
    stream.write(b"x" * (wordpress._WireStream.PIECE * 2 + 1), timeout=60)
    stream.read(1, timeout=60)
    assert net.given == [6.5, 5.5, 4.5, 3.5, 2.5, 1.5]
    with pytest.raises(httpcore.ReadTimeout):
        stream.read(1, timeout=60)
        stream.read(1, timeout=60)


# ---------- поиск имени ----------

def by_name(resolver, answer=None):
    return WordPressAdapter(WordPressCredentials("https://client.example", "echo-ai", "x" * 24), marker_secret=SECRET,
                            transport=httpx.MockTransport(answer or FakeWordPress()), resolver=resolver)


def test_slow_dns_does_not_outlive_the_deadline():
    release = threading.Event()

    def slow(host, port):
        release.wait(20)
        return resolve_public(host, port)
    try:
        with by_name(slow) as ad, in_time():
            assert ad.check_access(deadline=ad.deadline_in(LIMIT)).problem == "network"
    finally:
        release.set()


def test_name_is_not_looked_up_when_the_time_is_over():
    asked, late = [], {"now": 0.0}

    def resolver(host, port):
        asked.append(host)
        return resolve_public(host, port)

    def slow(request):
        late["now"] = 30.0
        return httpx.Response(200, json={"capabilities": {"publish_posts": True}})
    ad = WordPressAdapter(WordPressCredentials("https://client.example", "echo-ai", "x" * 24), marker_secret=SECRET,
                          transport=httpx.MockTransport(slow), resolver=resolver, clock=lambda: late["now"])
    until = ad.deadline_in(25)
    ad.check_access(deadline=until)
    assert ad.introspect(deadline=until) == ("unknown", None) and len(asked) == 1


def test_name_that_is_not_found_is_still_named():
    def missing(host, port):
        raise socket.gaierror("нет такого имени")
    with by_name(missing) as ad:
        assert ad.check_access().problem == "resolve"
