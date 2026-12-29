"""Локальная нагрузочная проверка кабинета. Запускать только на новой тестовой базе."""
import argparse
import asyncio
import hashlib
import ipaddress
import json
import math
import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ME = "/api/me"
PERIODS = tuple(f"/api/site/health/periods?source={s}&period=28"
                for s in ("goals", "search", "google_search", "google_traffic"))
# Запросы экранов сняты с собранного кабинета в браузере 23.12.2026: сначала /api/me, потом остальные разом.
SCREENS = {
    "Главная": ("/auth/methods", "/api/site/traffic-sources?days=28", *PERIODS, "/api/site/health/markers?period=28",
                "/api/ai-panel/results", "/api/package", "/api/brief", "/api/strategy", "/api/connections/wordpress",
                "/api/publishing", "/api/articles", "/api/site/plan", "/api/publish-connection", "/api/analysis",
                "/api/site/health/fresh", "/api/home/results?period=28", "/api/publishing", "/api/strategy",
                "/api/site/health/insights?period=28"),
    "Аналитика": ("/api/site/traffic-sources?days=28", *PERIODS, "/api/site/health/markers?period=28",
                  "/api/site/articles-contribution?period=28", "/api/site/health/fresh",
                  "/api/site/health/insights?period=28"),
    "Статьи": ("/api/articles", "/api/articles/auto-accept", "/api/publish-connection"),
}
STAIRS = (2, 3, 5, 10, 25, 50)
STAFF_SCREENS = {"Мои сайты": ("/api/projects", "/api/projects/overview"), "Клиенты": ("/api/admin/clients",)}


def local_host(host):
    if host in ("localhost", None):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def clear_libpq_environment():
    """Не позволяем переменным libpq переопределить адрес из проверенного URL, а прокси вывести запросы наружу."""
    for name in list(os.environ):
        if name.startswith("PG") or name.lower().endswith("_proxy"):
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


@contextmanager
def empty_database(raw):
    """Сессия в новой пустой тестовой базе; фиксируется при выходе."""
    from sqlalchemy import create_engine, func, select
    from sqlalchemy.orm import Session

    from echo_api.models import AppUser, Client

    engine = create_engine(validate_url(raw))
    try:
        with Session(engine, expire_on_commit=False) as db, db.begin():
            for model in (AppUser, Client):
                if db.scalar(select(func.count()).select_from(model)):
                    raise ValueError("База должна быть пустой. Создайте новую тестовую базу")
            yield db
    finally:
        engine.dispose()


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


def seed(raw, count):
    """Клиенты world.seed, их сессии и сотрудник, который ведет всех: (токен, клиент, метка), последним сотрудник."""
    from datetime import timedelta

    import world

    from echo_api.access import set_sections
    from echo_api.models import AppUser, Membership, UserSession, now

    with empty_database(raw) as db:
        made = world.seed(db, count)
        staff = AppUser(yandex_uid="load-staff", yandex_login="load-staff", display_name="Сотрудник",
                        platform_role="admin")
        db.add(staff)
        db.flush()
        set_sections(db, staff, {"clients"}, None)
        db.add_all([Membership(user_id=staff.id, client_id=client, role="owner") for _, client, _ in made])
        users = []
        for user_id, client, marker in [*made, (staff.id, made[0][1], None)]:
            token = secrets.token_urlsafe(32)
            db.add(UserSession(user_id=user_id, token_hash=hashlib.sha256(token.encode()).digest(),
                               expires_at=now() + timedelta(days=1), method="password"))
            users.append((token, client, marker))
    return users


def fill_numbers(raw):
    """Числа для экранов собирает настоящий ночной сбор (night.py) с подменой сервисов без задержки."""
    from night import environment

    subprocess.run([sys.executable, str(ROOT / "scripts/load/night.py"), "--child", "--api", "0", "--pagespeed", "0"],
                   env=environment(raw), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)


def serve(port):
    guard_network()
    import uvicorn

    uvicorn.run("echo_api.main:app", host="127.0.0.1", port=port, log_level="error", access_log=False)


def wrong_client(path, body, user):
    """Чужие данные в ответе: ошибка важнее скорости."""
    _, client, marker = user
    if marker is None:
        return None
    if path == ME and body["client"]["id"] != client:
        return "Неверный клиент"
    if path == "/api/articles" and (len(body) == 0 or any(not a["title"].startswith(marker) for a in body)):
        return "Чужие статьи"
    if path == "/api/brief" and marker not in json.dumps(body):
        return "Чужая анкета"
    return None


async def get(port, user, source, path, rows):
    started, error = time.perf_counter(), None
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            # адрес источника свой у каждого клиента, как за Caddy: ограничитель запросов считает по нему
            writer.write((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Forwarded-For: {source}\r\n"
                          f"Cookie: echo_session={user[0]}; __Host-echo_session={user[0]}\r\n"
                          "Connection: close\r\n\r\n").encode())
            answer = await asyncio.wait_for(reader.read(), 60)
        finally:
            writer.close()
        head, _, body = answer.partition(b"\r\n\r\n")
        status = int(head.split()[1])
        error = f"HTTP {status}" if status != 200 else wrong_client(path, json.loads(body), user)
    except (OSError, ValueError, KeyError, TypeError, IndexError, TimeoutError) as exc:
        error = type(exc).__name__
    rows.append((path, (time.perf_counter() - started) * 1000, error))


async def open_screen(port, user, n, name, paths, rows, screens):
    """Экран как в браузере: /api/me, затем все запросы сразу. Время экрана до последнего ответа."""
    started, source = time.perf_counter(), f"203.0.113.{n + 1}"
    await get(port, user, source, ME, rows)
    await asyncio.gather(*(get(port, user, source, path, rows) for path in paths))
    screens.append((name, (time.perf_counter() - started) * 1000, None))


async def together(port, users, name, paths):
    """Все клиенты открывают один экран в одну и ту же секунду: худший случай."""
    rows, screens = [], []
    await asyncio.gather(*(open_screen(port, u, n, name, paths, rows, screens) for n, u in enumerate(users)))
    return rows, screens


async def working_day(port, users, seconds, pause):
    """Каждый клиент открывает экраны по кругу раз в pause секунд, начала разнесены равномерно."""
    rows, screens, end = [], [], time.perf_counter() + seconds

    async def person(n, user):
        await asyncio.sleep(pause * n / len(users))
        turn = n
        while time.perf_counter() < end:
            name, paths = list(SCREENS.items())[turn % len(SCREENS)]
            started = time.perf_counter()
            await open_screen(port, user, n, name, paths, rows, screens)
            turn += 1
            await asyncio.sleep(max(0.0, pause - (time.perf_counter() - started)))

    await asyncio.gather(*(person(n, u) for n, u in enumerate(users)))
    return rows, screens


def percentile(values, fraction):
    return sorted(values)[max(0, math.ceil(len(values) * fraction) - 1)]


def spread(rows):
    out = {}
    for name in dict.fromkeys(r[0] for r in rows):
        values = [ms for n, ms, _ in rows if n == name]
        out[name] = {"count": len(values), "p50_ms": round(percentile(values, .5)),
                     "p95_ms": round(percentile(values, .95)), "max_ms": round(max(values))}
    return out


def summarize(rows, elapsed):
    """Запросы одного замера: число, ошибки, скорость и задержки по адресам."""
    return {"requests": len(rows), "seconds": round(elapsed, 1), "requests_per_second": round(len(rows) / elapsed, 1),
            "errors": sum(error is not None for *_, error in rows),
            "error_types": sorted({e for *_, e in rows if e}), "paths": spread(rows)}


def usage(pid):
    """Секунды процессора и мегабайты памяти процесса сервера."""
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    pages = int(Path(f"/proc/{pid}/statm").read_text().split()[1])
    return ((int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK"),
            pages * os.sysconf("SC_PAGE_SIZE") / 2**20)


def measure(pid, title, scenario):
    cpu = usage(pid)[0]
    started = time.perf_counter()
    rows, screens = asyncio.run(scenario)
    elapsed = time.perf_counter() - started
    after = usage(pid)
    print(json.dumps({"scenario": title, "server_cpu_seconds": round(after[0] - cpu, 1),
                      "server_cpu_share": round((after[0] - cpu) / elapsed, 2), "server_memory_mb": round(after[1]),
                      "screens": spread(screens), **summarize(rows, elapsed)}, ensure_ascii=False), flush=True)
    return any(error for *_, error in rows)


def run():
    clear_libpq_environment()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clients", type=int, default=50)
    parser.add_argument("--seconds", type=int, default=60, help="длительность сценария «рабочий день»")
    parser.add_argument("--pause", type=float, default=20, help="секунд между экранами одного клиента")
    parser.add_argument("--serve", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    raw = os.environ.get("DATABASE_URL", "")
    validate_url(raw)
    if args.serve:
        serve(args.serve)
        return
    if not 1 <= args.clients <= 100:
        parser.error("Клиентов от 1 до 100")
    from night import environment

    env = {**environment(raw), "ECHO_SITE_AUTO_PLAN": "off", "ECHO_SITE_PLAN_SWEEP": "off", "ECHO_FIRST_COLLECT": "off",
           "ECHO_FRESH_NUMBERS": "off"}
    os.environ.update(env)
    users = seed(raw, args.clients)
    fill_numbers(raw)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--serve", str(port)],
                               env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
        clients, staff, failed = users[:-1], users[-1:], False
        asyncio.run(together(port, clients[:1], "прогрев", SCREENS["Главная"]))
        for name, paths in SCREENS.items():
            failed |= measure(process.pid, f"{name}, один клиент", together(port, clients[:1], name, paths))
        for name, paths in STAFF_SCREENS.items():
            failed |= measure(process.pid, f"{name}, сотрудник ведет {args.clients}",
                              together(port, staff, name, paths))
        failed |= measure(process.pid, f"Рабочий день, {args.clients} клиентов, экран раз в {args.pause:g} с",
                          working_day(port, clients, args.seconds, args.pause))
        for count in [n for n in STAIRS if n < args.clients] + [args.clients]:  # до первой ступени с ошибками
            broken = measure(process.pid, f"Главная, клиентов в одну секунду: {count}",
                             together(port, clients[:count], "Главная", SCREENS["Главная"]))
            failed |= broken
            if broken:
                break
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
