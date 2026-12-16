"""Предел одновременных запросов к echo-api (остаток находки A2-02, решение 135). Настройки службы и опыт на настоящем
uvicorn: сверх предела служба отвечает 503, число принятых запросов не растет."""
import socket
import threading
import time

import pytest
import uvicorn

from echo_api.__main__ import LIMIT_CONCURRENCY, server_options


def test_server_options_have_concurrency_limit():
    opts = server_options()
    assert opts["limit_concurrency"] == LIMIT_CONCURRENCY
    # Ниже 50 ломается обычная нагрузка, выше 256 тела по 1 МиБ с запасом на выписки не помещаются в MemoryMax=1G.
    assert 50 <= opts["limit_concurrency"] <= 256


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _status(sock: socket.socket) -> bytes:
    sock.settimeout(0.3)
    try:
        return sock.recv(200).split(b"\r\n")[0]
    except (TimeoutError, OSError):
        return b""


@pytest.fixture
def small_server():
    """Настоящий uvicorn с боевыми настройками, но пределом 5, на свободном порту; приложение то же, что в бою."""
    port = _free_port()
    opts = {**server_options(), "port": port, "limit_concurrency": 5}
    server = uvicorn.Server(uvicorn.Config(**opts))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    assert server.started, "uvicorn не запустился"
    yield port
    server.should_exit = True
    thread.join(timeout=10)


def test_requests_over_limit_get_503(small_server):
    port = small_server
    head = (b"POST /public/audit HTTP/1.1\r\nHost: t\r\nContent-Type: application/json\r\n"
            b"Content-Length: 1000\r\n\r\nabc")  # тело не закончено: запрос остается открытым
    socks = []
    try:
        for _ in range(12):
            s = socket.create_connection(("127.0.0.1", port))
            s.sendall(head)
            socks.append(s)
            time.sleep(0.02)
        time.sleep(0.5)
        answers = [_status(s) for s in socks]
        rejected = [a for a in answers if a.startswith(b"HTTP/1.1 503")]
        waiting = [a for a in answers if a == b""]
        # Первые принятые ждут тело, остальные сразу получили 503; других ответов нет.
        assert len(rejected) >= 12 - 5 and len(waiting) <= 5
        assert len(rejected) + len(waiting) == 12
        # Новый запрос при заполненном пределе тоже получает 503, а не ставится в очередь.
        s = socket.create_connection(("127.0.0.1", port))
        socks.append(s)
        s.sendall(b"GET /health HTTP/1.1\r\nHost: t\r\n\r\n")
        assert _status(s).startswith(b"HTTP/1.1 503")
    finally:
        for s in socks:
            s.close()
