"""Локальная нагрузочная проверка кабинета. Запускать только на новой тестовой базе."""
import argparse
import concurrent.futures
import hashlib
import http.client
import ipaddress
import json
import math
import os
import secrets
import socket
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATHS = ("/api/me", "/api/brief", "/api/articles", "/api/site/health")


def local_host(host):
    if host in ("localhost", None):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def clear_libpq_environment():
    """Не позволяем переменным libpq переопределить адрес из проверенного URL."""
    for name in list(os.environ):
        if name.startswith("PG"):
            del os.environ[name]


def validate_url(raw):
    from sqlalchemy.engine import make_url

    url = make_url(raw)
    try:
        loopback = ipaddress.ip_address(url.host or "").is_loopback
    except ValueError:
        loopback = False
    if (url.drivername != "postgresql+psycopg" or not url.database
            or not url.database.startswith("echo_load_") or not loopback
            or not url.port or url.query):
        raise ValueError("Нужна локальная TCP база echo_load_* через psycopg без параметров")
    return url


def seed(raw, count):
    from datetime import timedelta

    from echo_api.models import (
        AppUser,
        Brief,
        Client,
        Membership,
        Site,
        UserSession,
        now,
    )
    from echo_api.publishing.content import ImportedArticle, import_article
    from sqlalchemy import create_engine, func, select
    from sqlalchemy.orm import Session

    engine = create_engine(validate_url(raw))
    users = []
    try:
        with Session(engine) as db, db.begin():
            for model in (AppUser, Client):
                if db.scalar(select(func.count()).select_from(model)):
                    raise ValueError("База должна быть пустой. Создайте новую тестовую базу")
            for i in range(count):
                marker = f"load-client-{i:03d}"
                user = AppUser(yandex_uid=marker, yandex_login=marker, display_name=marker)
                client = Client(name=marker, slug=marker)
                db.add_all([user, client])
                db.flush()
                token = secrets.token_urlsafe(32)
                db.add_all([
                    Membership(user_id=user.id, client_id=client.id, role="owner"),
                    UserSession(user_id=user.id, token_hash=hashlib.sha256(token.encode()).digest(),
                                expires_at=now() + timedelta(days=1), method="password"),
                    Brief(client_id=client.id, data={"company": marker}),
                    Site(client_id=client.id, url=f"https://{marker}.example", engine="wordpress"),
                ])
                db.flush()
                import_article(db, client.id, ImportedArticle(
                    slug="test-article", title=marker, html="<p>Тест</p>",
                    content_sha256=hashlib.sha256(marker.encode()).hexdigest(), merge_sha="a" * 40), now=now())
                users.append((token, str(client.id), marker))
    finally:
        engine.dispose()
    return users


def guard_network():
    # Не разрешаем исходящие обращения к внешним сервисам из приложения.
    connect = socket.socket.connect
    resolve = socket.getaddrinfo

    def guarded_connect(sock, address):
        if isinstance(address, tuple) and not local_host(address[0]):
            raise OSError("Внешняя сеть отключена")
        return connect(sock, address)

    def guarded_resolve(host, *args, **kwargs):
        if isinstance(host, bytes):
            host = host.decode()
        if not local_host(host):
            raise OSError("Внешняя сеть отключена")
        return resolve(host, *args, **kwargs)

    socket.socket.connect = guarded_connect
    socket.getaddrinfo = guarded_resolve


def serve(port):
    guard_network()
    import uvicorn

    uvicorn.run("echo_api.main:app", host="127.0.0.1", port=port, log_level="error", access_log=False)


def worker(port, user, rounds, barrier):
    token, client_id, marker = user
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    rows = []
    barrier.wait(timeout=60)
    try:
        for _ in range(rounds):
            for path in PATHS:
                started = time.perf_counter()
                error = None
                try:
                    connection.request("GET", path, headers={"Cookie": "echo_session=" + token})
                    response = connection.getresponse()
                    body = response.read()
                    if response.status != 200:
                        error = f"HTTP {response.status}"
                    elif path == "/api/me" and json.loads(body)["client"]["id"] != client_id:
                        error = "Неверный клиент"
                    elif path == "/api/brief" and marker not in body.decode():
                        error = "Не найден маркер клиента"
                    elif path == "/api/articles" and [a["title"] for a in json.loads(body)] != [marker]:
                        error = "Неверные статьи клиента"
                    elif path == "/api/site/health" and json.loads(body)["site"] != f"https://{marker}.example":
                        error = "Неверный сайт клиента"
                    else:
                        json.loads(body)
                except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
                    error = type(exc).__name__
                    connection.close()
                rows.append((path, (time.perf_counter() - started) * 1000, error))
    finally:
        connection.close()
    return rows


def summarize(rows, elapsed):
    def percentile(values, fraction):
        return sorted(values)[max(0, math.ceil(len(values) * fraction) - 1)]

    result = {"requests": len(rows), "seconds": round(elapsed, 3),
              "requests_per_second": round(len(rows) / elapsed, 2),
              "errors": sum(error is not None for _, _, error in rows), "paths": {}}
    for path in PATHS:
        values = [ms for p, ms, _ in rows if p == path]
        result["paths"][path] = {"p50_ms": round(statistics.median(values), 2),
                                 "p95_ms": round(percentile(values, .95), 2),
                                 "max_ms": round(max(values), 2)}
    return result


def run():
    clear_libpq_environment()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clients", type=int, nargs="+", default=[10, 50])
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--serve", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.serve:
        validate_url(os.environ.get("DATABASE_URL", ""))
        serve(args.serve)
        return
    if any(n not in (10, 50) for n in args.clients) or args.rounds < 1:
        parser.error("Число клиентов 10 или 50, число кругов положительное")
    raw = os.environ.get("DATABASE_URL", "")
    validate_url(raw)
    users = seed(raw, max(args.clients))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    env = {"PATH": os.environ.get("PATH", ""), "DATABASE_URL": raw,
           "PYTHONPATH": str(ROOT / "app"), "ECHO_SITE_AUTO_PLAN": "off",
           "ECHO_SITE_PLAN_SWEEP": "off", "ECHO_FIRST_COLLECT": "off",
           "ECHO_FRESH_NUMBERS": "off", "ECHO_WM_DETAILS": "off",
           "ECHO_WM_QUERIES": "0", "ECHO_SUPERADMIN_YANDEX_LOGIN": "-"}
    process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--serve", str(port)],
                               env=env, stdout=subprocess.DEVNULL)
    try:
        for _ in range(300):
            if process.poll() is not None:
                raise RuntimeError("Сервер завершился при запуске")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=.2):
                    break
            except OSError:
                time.sleep(.1)
        else:
            raise RuntimeError("Сервер не запустился вовремя")
        failed = False
        for count in args.clients:
            barrier = threading.Barrier(count + 1)
            with concurrent.futures.ThreadPoolExecutor(max_workers=count) as pool:
                futures = [pool.submit(worker, port, user, args.rounds, barrier) for user in users[:count]]
                barrier.wait(timeout=60)
                started = time.perf_counter()
                rows = [row for future in futures for row in future.result()]
                elapsed = time.perf_counter() - started
            report = summarize(rows, elapsed)
            report["clients"] = count
            report["configuration"] = {"rounds": args.rounds, "paths": list(PATHS),
                                       "workers": count, "server_workers": 1,
                                       "database": "PostgreSQL, локальная", "transport": "HTTP loopback",
                                       "network_guard": "ограничение Python-сокетов"}
            report["error_types"] = sorted({e for _, _, e in rows if e})
            print(json.dumps(report, ensure_ascii=False), flush=True)
            failed |= bool(report["errors"])
        if failed:
            raise SystemExit(1)
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "app"))
    run()
