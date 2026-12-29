"""Очередь запросов к базе (Issue 1099): много одновременных запросов не должны запирать API.

До предела запросы занимали все соединения пула и ждали свободного потока, а потоки ждали соединений:
30 секунд тишины, затем ответы 500. Хватало пяти человек, одновременно открывших Главную.
"""
import asyncio
import time

import httpx
import pytest
from fastapi import BackgroundTasks, Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import InternalError
from sqlalchemy.orm import Session

from echo_api import alerts, api_errors, author_admission, database, main
from echo_api.author_admission import PATH
from echo_api.database import DB_REQUESTS, get_db, session_factory
from echo_api.main import app as real_app

REQUESTS = 150  # больше потоков FastAPI (40) и всех соединений пула вместе
BACKGROUND = 19  # соединения фоновых работ API: 15 потоков и 4 обходчика


@pytest.fixture
def own_pool(db, monkeypatch):
    """Свой пул на тест: в общем могли остаться соединения других тестов. Часть, которую на сервере берут
    фоновые работы, из него вычтена."""
    monkeypatch.setattr(database, "POOL_OVERFLOW", database.POOL_OVERFLOW - BACKGROUND)
    session_factory.cache_clear()
    yield
    session_factory().kw["bind"].dispose()
    session_factory.cache_clear()


def _who(db=Depends(get_db)):
    db.execute(text("SELECT 1"))  # соединение занято до конца запроса, как у проверки входа
    return db


def _app():
    app = FastAPI()
    app.state.now = app.state.peak = 0

    @app.get("/two")
    def two(who=Depends(_who), db=Depends(get_db)):
        assert who is db  # одна сессия и одно место в очереди на запрос
        app.state.now += 1
        app.state.peak = max(app.state.peak, app.state.now)
        with session_factory()() as second:  # второе соединение, как у журнала
            second.execute(text("SELECT pg_sleep(0.01)"))
        app.state.now -= 1
        return "ok"

    @app.get("/broken")
    def broken(db=Depends(_who)):
        raise RuntimeError("сбой маршрута")

    return app


def _burst(app, path, count):
    async def run():
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://t", timeout=60) as client:
            return [r.status_code for r in await asyncio.gather(*(client.get(path) for _ in range(count)))]

    return asyncio.run(run())


def test_burst_does_not_lock_the_pool(own_pool):
    app, started = _app(), time.monotonic()
    codes = _burst(app, "/two", REQUESTS)
    assert codes == [200] * REQUESTS
    assert time.monotonic() - started < 20  # взаимная блокировка держала 30 секунд
    assert app.state.peak <= DB_REQUESTS


def test_failed_requests_give_the_turn_back(own_pool):
    app = _app()
    assert set(_burst(app, "/broken", DB_REQUESTS * 3)) == {500}
    assert _burst(app, "/two", 5) == [200] * 5
    assert session_factory().kw["bind"].pool.checkedout() == 0


def test_unsent_body_does_not_take_a_turn(own_pool):
    """Маршрут без входа читает тело до очереди: иначе 40 недосланных запросов без токена запирали весь API."""
    small = _app()

    async def run():
        async def never():
            await asyncio.Event().wait()

        async def ignore(message):
            pass

        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
                 "scheme": "http", "path": PATH, "raw_path": PATH.encode(), "query_string": b"", "root_path": "",
                 "headers": [(b"host", b"t"), (b"content-length", b"2000")], "client": ("203.0.113.1", 1),
                 "server": ("t", 80)}
        app = FastAPI()
        app.include_router(author_admission.router)
        hung = [asyncio.create_task(app({**scope}, never, ignore)) for _ in range(DB_REQUESTS * 2)]
        await asyncio.sleep(0.3)
        assert not any(t.done() for t in hung)
        try:
            transport = httpx.ASGITransport(app=small)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
                return (await asyncio.wait_for(client.get("/two"), 5)).status_code
        finally:
            for t in hung:
                t.cancel()
            await asyncio.gather(*hung, return_exceptions=True)

    assert asyncio.run(run()) == 200


def test_all_routes_share_one_turn():
    """Предел считается по объекту Depends: у каждого маршрута с базой он должен быть один и тот же."""
    def walk(dependant):
        for sub in dependant.dependencies:
            yield sub
            yield from walk(sub)

    def leaves(routes):
        for route in routes:
            inner = getattr(route, "original_router", None)
            yield from leaves(inner.routes) if inner else [route]

    turns, with_db = set(), 0
    for route in leaves(real_app.routes):
        subs = list(walk(route.dependant)) if hasattr(route, "dependant") else []
        if any(s.call is get_db for s in subs):
            with_db += 1
            mine = {s.concurrency for s in subs if s.call is database._db_turn}
            assert len(mine) == 1 and None not in mine, route.path
            turns |= mine
    assert with_db > 100
    assert len(turns) == 1


def _limits(db):
    return [db.scalar(text("SHOW " + name)) for name in database.REQUEST_LIMITS]


def test_request_limits_live_only_in_request_transactions(own_pool):
    """Issue #634, A6-03. Пределы у запроса API в каждой его транзакции и после точки сохранения; ночным службам и
    фоновым работам, которые берут то же соединение из пула, они не достаются."""
    open_db = database.get_db(None)
    db = next(open_db)
    assert _limits(db) == ["1min", "5min"]
    db.rollback()
    with db.begin_nested():
        assert _limits(db) == ["1min", "5min"]
        db.execute(text("SET LOCAL statement_timeout = '2s'"))  # свой срок короче общего действует
    with db.begin_nested():
        assert _limits(db) == ["2s", "5min"]
    open_db.close()
    with session_factory()() as service:
        assert _limits(service) == ["0", "0"]
    # то же без возврата в пул: в тестах conftest сбрасывает настройки соединения при возврате, на сервере нет
    with database.get_engine().connect() as conn:
        with Session(conn) as request:
            request.info[database._LIMITED] = True
            assert _limits(request) == ["1min", "5min"]
            request.commit()
        assert conn.scalar(text("SHOW statement_timeout")) == "0"
        assert conn.scalar(text("SHOW idle_in_transaction_session_timeout")) == "0"


def test_new_connection_does_not_wait_forever(db):
    assert database.CONNECT_TIMEOUT == 10
    with database.get_engine().connect() as conn:
        assert conn.connection.driver_connection.info.get_parameters()["connect_timeout"] == "10"
        assert conn.scalar(text("SHOW jit")) == "off"  # короткие запросы не компилируем


def test_read_only_from_environment_is_kept(db, monkeypatch):
    """echo-ctl запускает проверки с PGOPTIONS «только чтение»: выключенный JIT его не отменяет."""
    monkeypatch.setenv("PGOPTIONS", "-c default_transaction_read_only=on")
    with database.get_engine().connect() as conn:
        assert conn.scalar(text("SHOW jit")) == "off"
        with pytest.raises(InternalError, match="read-only"):
            conn.execute(text("CREATE TABLE must_not_exist (id int)"))


def test_stuck_statement_fails_and_frees_the_connection(own_pool, monkeypatch):
    """Запрос ждет чужую блокировку: база обрывает его сама, маршрут отвечает ошибкой, место в очереди свободно."""
    monkeypatch.setattr(database, "_LIMITS_SQL", "SET LOCAL statement_timeout = '200ms'")
    app = _app()

    @app.get("/stuck")
    def stuck(db=Depends(get_db)):
        db.execute(text("SELECT pg_advisory_xact_lock(634)"))

    with session_factory()() as other:
        other.execute(text("SELECT pg_advisory_xact_lock(634)"))
        started = time.monotonic()
        assert _burst(app, "/stuck", 5) == [500] * 5
        assert time.monotonic() - started < 10
    assert _burst(app, "/two", 5) == [200] * 5


@pytest.fixture
def real_routes(own_pool, monkeypatch):
    """Маршруты в настоящем приложении и перехваченные оповещения команде."""
    sent = []
    monkeypatch.setattr(alerts, "send_async", sent.append)
    monkeypatch.setattr(main, "_errors", api_errors.ErrorMeter())
    before = list(real_app.router.routes)

    def slow(item: str, db=Depends(get_db)):
        db.execute(text("SELECT pg_sleep(5), :item"), {"item": item})

    def wrong(db=Depends(get_db)):
        db.execute(text("SELECT нет_такой_колонки"))

    real_app.add_api_route("/api/zz-slow/{item}", slow, methods=["GET"])
    real_app.add_api_route("/public/zz-slow/{item}", slow, methods=["GET"])
    async def late(tasks: BackgroundTasks, db=Depends(get_db)):
        tasks.add_task(wrong, db)
        return "ok"

    real_app.add_api_route("/api/zz-wrong", wrong, methods=["GET"])
    real_app.add_api_route("/api/zz-late", late, methods=["GET"])
    yield TestClient(real_app, raise_server_exceptions=False), sent
    real_app.router.routes[:] = before


@pytest.mark.parametrize("path,origin", [("/api/zz-slow/tayna", main._CABINET_ORIGIN),
                                         ("/public/zz-slow/tayna", main._PUBLIC_ORIGINS[0])])
def test_statement_over_the_limit_answers_503_and_the_team_knows(real_routes, monkeypatch, caplog, path, origin):
    """Обрыв по сроку это «повторите», а не ошибка сервиса; причину команда видит как у 500, без значений запроса."""
    monkeypatch.setattr(database, "_LIMITS_SQL", "SET LOCAL statement_timeout = '100ms'")
    client, sent = real_routes
    reply = client.get(path, headers={"Origin": origin})
    assert (reply.status_code, reply.json()) == (503, {"error": "database_timeout"})
    assert reply.headers["access-control-allow-origin"] == origin
    assert main._errors.total == len(sent) == 1
    assert "QueryCanceled на GET %s" % path.replace("tayna", "{item}") in sent[0]
    assert "pg_sleep" in caplog.text and "tayna" not in caplog.text + sent[0]


def test_other_database_errors_stay_500(real_routes):
    client, sent = real_routes
    reply = client.get("/api/zz-wrong")
    assert (reply.status_code, reply.json()) == (500, {"error": "internal_error"})
    assert main._errors.total == len(sent) == 1  # одна ошибка: одно оповещение


def test_database_error_after_the_answer_keeps_its_name(real_routes):
    """Работа после ответа упала в базе: Starlette заменяет ошибку своей, команде нужна настоящая."""
    client, sent = real_routes
    assert client.get("/api/zz-late").status_code == 200
    assert len(sent) == 1 and "ProgrammingError на GET /api/zz-late" in sent[0]


def test_pool_is_larger_than_the_queue():
    total = database.POOL_SIZE + database.POOL_OVERFLOW
    assert total > DB_REQUESTS + BACKGROUND  # иначе первые соединения разберут весь пул, вторых не будет никогда
    assert total <= 75  # у PostgreSQL 97 на всех: еще таймеры, публикатор, резервная копия
