#!/usr/bin/env python3
"""TLS-прокладка стенда WordPress (Issue #367): https://127.0.0.1:8443 -> http://127.0.0.1:8088, только localhost.

Нужна, чтобы проверять на стенде то, что боевой код делает только по https: безопасная правка сайта (site_edit._same_url) узнает
свою запись по ссылке https. Сертификат самоподписанный, создается скриптом setup.sh в каталоге стенда; адаптеры в проверке
получают его как доверенный (SSL-контекст в transport), общие списки доверия машины не меняются.
Запуск: tls_front.py <cert.pem> <key.pem>. Слушает только 127.0.0.1. Тело запросов не читает и не пишет в журнал:
передает байты как есть.
"""
import select
import socket
import ssl
import sys
import threading

LISTEN = ("127.0.0.1", 8443)
BACKEND = ("127.0.0.1", 8088)


def pipe(a, b):
    """Байты между двумя сокетами, пока один из них не закроется."""
    try:
        while True:
            ready, _, _ = select.select([a, b], [], [], 120)
            if not ready:
                return
            for src in ready:
                data = src.recv(65536)
                if not data:
                    return
                (b if src is a else a).sendall(data)
    except OSError:
        return
    finally:
        for s in (a, b):
            try:
                s.close()
            except OSError:
                pass


def serve(conn, ctx):
    try:
        tls = ctx.wrap_socket(conn, server_side=True)
        back = socket.create_connection(BACKEND, timeout=10)
    except OSError:
        conn.close()
        return
    pipe(tls, back)


def main():
    if len(sys.argv) != 3:
        sys.exit("использование: tls_front.py cert.pem key.pem")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(sys.argv[1], sys.argv[2])
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(LISTEN)
    srv.listen(32)
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=serve, args=(conn, ctx), daemon=True).start()


if __name__ == "__main__":
    main()
