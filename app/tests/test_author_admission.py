"""Допуск автора статей по токену GitHub OIDC: `POST /api/author/admission` (Issue #1111, #625).

Ключ RSA свой, список ключей GitHub подменен (httpx.MockTransport), сеть не вызывается. Проверяется: каждый отказ
токена отдельно и одним ответом; к GitHub не больше одного обращения в минуту; без годного токена база не читается;
допуск и каждый его отказ; место в месяце как у импорта; маршрут ничего не пишет; сбой базы не дает допуска.
"""
import base64
import hashlib
import hmac
import json
import logging
import time
from datetime import UTC, date, datetime

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from notify_support import make_article
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from test_strategy_api import t
from test_strategy_generation_input import ready

from echo_api import author_admission, brief, github_oidc, strategy_service
from echo_api import generation_input as gen
from echo_api.database import get_db
from echo_api.main import app
from echo_api.models import Client, DeletionRequest
from echo_api.publishing import importer

H = {"Origin": ORIGIN}
URL = "/api/author/admission"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)
SHA0 = "0" * 64
MONTH = "2031-05"


def b64(data):
    data = data if isinstance(data, bytes) else json.dumps(data).encode()
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def jwk(key, kid):
    pub = key.public_key().public_numbers()
    return {"kty": "RSA", "use": "sig", "alg": "RS256", "kid": kid, "e": b64(pub.e.to_bytes(3)),
            "n": b64(pub.n.to_bytes((pub.n.bit_length() + 7) // 8))}


def claims(**change):
    now = int(time.time())
    out = {"iss": "https://token.actions.githubusercontent.com", "aud": "echo-author-admission",
           "repository": "bogdan0dzuba/ech-content", "repository_id": "1498024802", "repository_owner_id": "90786425",
           "ref": "refs/heads/main", "event_name": "schedule", "iat": now, "nbf": now - 300, "exp": now + 300,
           "workflow_ref": "bogdan0dzuba/ech-content/.github/workflows/author.yml@refs/heads/main"}
    out.update(change)
    return {k: v for k, v in out.items() if v is not None}


def token(body=None, key=KEY, **head):
    signing = "%s.%s" % (b64({"alg": "RS256", "typ": "JWT", "kid": "k1", **head}), b64(body or claims()))
    return signing + "." + b64(key.sign(signing.encode(), padding.PKCS1v15(), hashes.SHA256()))


class GitHub:
    """Поддельный адрес ключей: считает обращения, отвечает заданным."""

    def __init__(self):
        self.calls, self.now, self.answer = 0, 1000.0, None
        self.keys = [jwk(KEY, "k1")]

    def __call__(self, request):
        assert str(request.url) == "https://token.actions.githubusercontent.com/.well-known/jwks"
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer or httpx.Response(200, json={"keys": self.keys})


@pytest.fixture
def github(monkeypatch):
    fake = GitHub()
    monkeypatch.setattr(github_oidc, "verifier",
                        github_oidc.Verifier(httpx.MockTransport(fake), clock=lambda: fake.now))
    monkeypatch.setattr(author_admission, "_logged", {})
    return fake


@pytest.fixture
def machine(env):
    """Исполнитель: без cookie и без Origin."""
    return TestClient(app, raise_server_exceptions=False)


class NoDb:
    def __getattr__(self, name):
        raise AssertionError("база прочитана до проверки токена")


@pytest.fixture
def no_db():
    app.dependency_overrides[get_db] = lambda: NoDb()
    yield
    app.dependency_overrides.pop(get_db)


TOPICS_BODY = {"kind": "topics", "client": "shop-ru", "brief_sha": SHA0}


def ask(machine, body, tok=None):
    return machine.post(URL, json=body, headers={"Authorization": "Bearer " + (tok or token())})


# ---- токен ------------------------------------------------------------------------------------------------------

def hs256():
    """Подмена алгоритма: подпись HMAC открытым ключом, который известен всем."""
    signing = "%s.%s" % (b64({"alg": "HS256", "typ": "JWT", "kid": "k1"}), b64(claims()))
    return signing + "." + b64(hmac.new(jwk(KEY, "k1")["n"].encode(), signing.encode(), hashlib.sha256).digest())


NOW = int(time.time())
WF = "bogdan0dzuba/ech-content/.github/workflows/"
BAD_TOKENS = {
    "чужой репозиторий": (lambda: token(claims(repository="someone/ech-content")), "bad_repository"),
    "другой номер репозитория": (lambda: token(claims(repository_id="1")), "bad_repository_id"),
    "номер репозитория числом": (lambda: token(claims(repository_id=1498024802)), "bad_repository_id"),
    "чужой владелец": (lambda: token(claims(repository_owner_id="1")), "bad_repository_owner_id"),
    "чужой workflow": (lambda: token(claims(workflow_ref=WF + "other.yml@refs/heads/main")), "bad_workflow_ref"),
    "workflow с ветки": (lambda: token(claims(workflow_ref=WF + "author.yml@refs/heads/x")), "bad_workflow_ref"),
    "чужая ветка": (lambda: token(claims(ref="refs/heads/gen/x")), "bad_ref"),
    "pull_request": (lambda: token(claims(event_name="pull_request")), "bad_event_name"),
    "push": (lambda: token(claims(event_name="push")), "bad_event_name"),
    "событие списком": (lambda: token(claims(event_name=["schedule"])), "bad_event_name"),
    "нет события": (lambda: token(claims(event_name=None)), "bad_event_name"),
    "другая aud": (lambda: token(claims(aud="https://github.com/bogdan0dzuba")), "bad_aud"),
    "aud списком": (lambda: token(claims(aud=["echo-author-admission", "x"])), "bad_aud"),
    "другой издатель": (lambda: token(claims(iss="https://evil.test")), "bad_iss"),
    "просрочен": (lambda: token(claims(exp=NOW - 3600)), "expired"),
    "без срока": (lambda: token(claims(exp=None)), "bad_exp"),
    "срок строкой": (lambda: token(claims(exp=str(NOW + 300))), "bad_exp"),
    "еще не действует": (lambda: token(claims(nbf=NOW + 3600)), "not_yet_valid"),
    "выпущен в будущем": (lambda: token(claims(iat=NOW + 3600)), "not_yet_valid"),
    "alg none": (lambda: "%s.%s.%s" % (b64({"alg": "none", "kid": "k1"}), b64(claims()), b64(b"x")), "bad_alg"),
    "alg none без подписи": (lambda: "%s.%s." % (b64({"alg": "none", "kid": "k1"}), b64(claims())), "malformed"),
    "HS256": (hs256, "bad_alg"),
    "crit": (lambda: token(crit=["b64"]), "bad_alg"),
    "неизвестный kid": (lambda: token(kid="k2"), "unknown_kid"),
    "нет kid": (lambda: token(kid=None), "unknown_kid"),
    "чужой ключ": (lambda: token(key=OTHER), "bad_signature"),
    "подмена полей": (lambda: ".".join([token().split(".")[0], b64(claims(jti="1")), token().split(".")[2]]),
                      "bad_signature"),
    "слишком длинный": (lambda: token(claims(pad="x" * 9000)), "malformed"),
    "не токен": (lambda: "abc", "malformed"),
    "глубокая вложенность": (lambda: "%s.e30.eA" % b64(b"[" * 5000), "malformed"),
}


@pytest.mark.parametrize("name", BAD_TOKENS)
def test_bad_token_is_refused_alike_and_before_database(name, machine, github, no_db, caplog):
    make, code = BAD_TOKENS[name]
    with caplog.at_level(logging.INFO, logger="echo_api"):
        r = ask(machine, TOPICS_BODY, make())
    assert r.status_code == 401 and r.json() == {"error": "unauthorized"}
    assert r.headers["cache-control"] == "no-store"
    assert [x.getMessage() for x in caplog.records if x.name.startswith("echo_api")] == [
        "author_admission token=%s" % code]


@pytest.mark.parametrize("header", [None, "", "Bearer", "Bearer ", "Basic abc"])
def test_no_token_reveals_nothing(header, machine, github, no_db):
    for body in (json.dumps(TOPICS_BODY), "не json", ""):
        r = machine.post(URL, content=body.encode(), headers={} if header is None else {"Authorization": header})
        assert r.status_code == 401 and r.json() == {"error": "unauthorized"}
    assert github.calls == 0


def test_cookie_session_is_not_an_entry(web, github):
    sign_in(web)
    r = web.post(URL, json=TOPICS_BODY, headers=H)
    assert r.status_code == 401 and r.json() == {"error": "unauthorized"}


def test_only_this_path_and_method_skip_origin(machine, github):
    for method, path in (("PUT", URL), ("POST", URL + "/"), ("POST", URL + "/x"), ("POST", "/api/brief")):
        assert machine.request(method, path).json() == {"error": "forbidden_origin"}


def test_body_limit_goes_first(machine, github, no_db):
    r = machine.post(URL, content=b"x" * 5000)
    assert r.status_code == 413 and r.json() == {"error": "too_large"}
    r = machine.post(URL, content=iter([b"x" * 3000, b"x" * 3000]))
    assert r.status_code == 413
    assert github.calls == 0


GONE = [httpx.ConnectError("нет сети"), httpx.ReadTimeout("долго"), httpx.Response(500),
        httpx.Response(302, headers={"Location": "https://evil.test/jwks"}, json={"keys": [jwk(KEY, "k1")]}),
        httpx.Response(200, text="не json"),
        httpx.Response(200, json={"keys": []}),
        httpx.Response(200, json={"keys": [], "pad": "x" * (github_oidc.MAX_JWKS + 1)}),
        httpx.Response(200, json={"keys": [{**jwk(KEY, "k1"), "n": b64(b"\xff" * 64)}]})]


@pytest.mark.parametrize("answer", GONE, ids=lambda a: type(a).__name__ + str(getattr(a, "status_code", "")))
def test_keys_unavailable_is_refusal(answer, machine, github, no_db):
    github.answer = answer
    r = ask(machine, TOPICS_BODY)
    assert r.status_code == 503 and r.json() == {"error": "unavailable"}
    github.answer = None
    assert ask(machine, TOPICS_BODY).status_code == 503 and github.calls == 1  # следующая попытка через минуту


def test_keys_are_cached_and_refreshed_at_most_once_a_minute(github):
    v = github_oidc.verifier
    assert v.verify(token())["event_name"] == "schedule"
    assert v.verify(token(claims(event_name="workflow_dispatch")))
    assert github.calls == 1
    github.keys = [jwk(OTHER, "k2")]  # GitHub сменил ключ
    for _ in range(3):
        with pytest.raises(github_oidc.TokenError, match="unknown_kid"):
            v.verify(token(key=OTHER, kid="k2"))
    assert github.calls == 1
    github.now += 60
    assert v.verify(token(key=OTHER, kid="k2"))
    with pytest.raises(github_oidc.TokenError, match="unknown_kid"):
        v.verify(token())  # отозванный GitHub ключ больше не годится
    assert github.calls == 2


def test_slow_keys_answer_is_cut_by_total_deadline(monkeypatch):
    """Срок шага не ловит отдачу по кусочкам: весь ответ должен уложиться в DEADLINE."""
    clock = [0.0]

    class Slow(httpx.SyncByteStream):
        def __iter__(self):
            for part in (b'{"keys": [', json.dumps(jwk(KEY, "k1")).encode(), b"]}"):
                clock[0] += github_oidc.DEADLINE * 0.6
                yield part

    monkeypatch.setattr(github_oidc, "time", type("T", (), {"monotonic": staticmethod(lambda: clock[0])}))
    v = github_oidc.Verifier(httpx.MockTransport(lambda r: httpx.Response(200, stream=Slow())), clock=lambda: 1000.0,
                             wall=time.time)
    with pytest.raises(github_oidc.KeysUnavailable):
        v.verify(token())


def test_keys_request_ignores_proxy_environment(github, monkeypatch):
    """Адрес ключей зашит: прокси из окружения службы не должен стоять между сервером и GitHub."""
    seen, real = [], httpx.Client
    monkeypatch.setattr(github_oidc.httpx, "Client", lambda **kw: seen.append(kw) or real(**kw))
    github_oidc.verifier.verify(token())
    assert [(kw["trust_env"], kw["follow_redirects"]) for kw in seen] == [(False, False)]


def test_refused_tokens_log_one_line_a_minute(machine, github, no_db, caplog, monkeypatch):
    clock = [5000.0]
    monkeypatch.setattr(author_admission, "time", type("T", (), {"monotonic": staticmethod(lambda: clock[0])}))
    with caplog.at_level(logging.INFO, logger="echo_api.author_admission"):
        for _ in range(3):
            ask(machine, TOPICS_BODY, "abc")
        assert len(caplog.records) == 1
        ask(machine, TOPICS_BODY, token(key=OTHER))  # другая причина видна сразу
        assert len(caplog.records) == 2
        clock[0] += author_admission.LOG_EVERY
        ask(machine, TOPICS_BODY, "abc")
    assert len(caplog.records) == 3


def test_stale_keys_are_not_used_when_github_is_down(github):
    v = github_oidc.verifier
    v.verify(token())
    github.answer = httpx.ConnectError("нет сети")
    github.now += 120
    with pytest.raises(github_oidc.TokenError, match="unknown_kid"):
        v.verify(token(kid="k9"))  # неудачное обновление набор в памяти не портит
    assert v.verify(token())
    github.now += github_oidc.KEYS_TTL
    with pytest.raises(github_oidc.KeysUnavailable):
        v.verify(token())


# ---- запрос -----------------------------------------------------------------------------------------------------

GOOD = {"kind": "articles", "client": "shop-ru", "brief_sha": SHA0, "plan_sha": SHA0, "topics": ["stul"],
        "month": MONTH}
BAD_BODIES = [
    None, [], "x", {}, {**GOOD, "kind": "other"}, {**GOOD, "extra": 1}, {**GOOD, "client": "../x"},
    {**GOOD, "client": "shop-ru\n"}, {**GOOD, "client": 5}, {**GOOD, "brief_sha": "0" * 12},
    {**GOOD, "plan_sha": "A" * 64}, {**GOOD, "topics": []}, {**GOOD, "topics": ["a", "b", "c", "d"]},
    {**GOOD, "topics": ["a", "a"]}, {**GOOD, "topics": "stul"}, {**GOOD, "topics": ["Стул"]},
    {**GOOD, "topics": ["a\0"]}, {**GOOD, "topics": ["a" * 151]}, {**GOOD, "month": "2031-13"},
    {**GOOD, "month": "2031-5"}, {**GOOD, "month": "٢٠٣١-05"}, {k: v for k, v in GOOD.items() if k != "month"},
    {**TOPICS_BODY, "month": MONTH}, {**TOPICS_BODY, "topics": ["a"]},
]


@pytest.mark.parametrize("body", BAD_BODIES, ids=range(len(BAD_BODIES)))
def test_body_is_strict(body, machine, github, no_db):
    r = ask(machine, body)
    assert r.status_code == 422 and r.json() == {"error": "invalid_request"}


# ---- допуск -----------------------------------------------------------------------------------------------------

def request_of(db, cid, **change):
    """Запрос так, как его соберет исполнитель по файлам ech-content."""
    db.expire_all()
    client = db.get(Client, cid)
    prep = gen.prepare(db, client)
    out = {"kind": "articles", "client": client.slug, "brief_sha": brief.public_state(db, cid)["full_sha"],
           "plan_sha": prep["plan"]["plan_sha"], "topics": [r["slug"] for r in prep["rows"]][:1], "month": MONTH}
    db.rollback()
    return {**out, **change}


def answer(machine, body):
    r = ask(machine, body)
    assert r.status_code == 200, r.text
    assert set(r.json()) == {"code", "month_left"}
    return r.json()["code"], r.json()["month_left"]


def counts(db):
    db.rollback()
    tables = db.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).all()
    return {n: db.scalar(text('SELECT count(*) FROM "%s"' % n)) for n in tables}


def test_admission_ok_then_pause_and_resume(web, db, gw, monkeypatch, machine, github, caplog):
    _, cid = ready(web, db, gw, monkeypatch)
    body = request_of(db, cid)
    before = counts(db)
    with caplog.at_level(logging.INFO, logger="echo_api.author_admission"):
        assert answer(machine, body) == ("ok", 5)
        db.execute(text("UPDATE client SET status = 'suspended' WHERE id = :id"), {"id": cid})
        db.commit()
        assert answer(machine, body) == ("service_hold", None)
    db.execute(text("UPDATE client SET status = 'active' WHERE id = :id"), {"id": cid})
    db.commit()
    assert answer(machine, body) == ("ok", 5)
    assert counts(db) == before
    tag = str(cid)[:8]
    assert [x.getMessage() for x in caplog.records if x.name == "echo_api.author_admission"] == [
        "author_admission kind=articles code=ok project=" + tag,
        "author_admission kind=articles code=service_hold project=" + tag]


def test_transaction_is_read_only(web, db, gw, monkeypatch, machine, github):
    """Запись из этого маршрута отклоняет сама база, даже если ее добавят в общие правила."""
    _, cid = ready(web, db, gw, monkeypatch)
    body = request_of(db, cid)
    monkeypatch.setattr(author_admission.content_admission, "check", lambda s, *a: s.execute(
        text("UPDATE client SET name = 'x'")) and "ok")
    r = ask(machine, body)
    assert r.status_code == 503 and r.json() == {"error": "unavailable"}


def test_checks_see_one_snapshot(web, db, gw, monkeypatch, machine, github):
    """Все проверки одного запроса читают один снимок базы, иначе пауза между ними дала бы смешанный ответ."""
    _, cid = ready(web, db, gw, monkeypatch)
    seen = []
    monkeypatch.setattr(author_admission.content_admission, "check", lambda s, *a: seen.append(
        s.scalar(text("SHOW transaction_isolation"))) or "ok")
    assert ask(machine, request_of(db, cid)).status_code == 200
    assert seen == ["repeatable read"]


def test_removed_or_other_plan(web, db, gw, monkeypatch, machine, github):
    _, cid = ready(web, db, gw, monkeypatch)
    body = request_of(db, cid)
    assert answer(machine, {**body, "plan_sha": SHA0}) == ("stale_plan", None)
    db.execute(text("UPDATE strategy SET approved_sha = NULL, approved_at = NULL WHERE client_id = :id"), {"id": cid})
    db.commit()
    assert answer(machine, body) == ("no_plan", None)


def test_changed_brief(web, db, gw, monkeypatch, machine, github):
    boss, cid = ready(web, db, gw, monkeypatch)
    body = request_of(db, cid)
    topics = {"kind": "topics", "client": body["client"], "brief_sha": body["brief_sha"]}
    assert answer(machine, {**body, "brief_sha": SHA0}) == ("stale_brief", None)
    assert web.put("/api/brief", json={"data": {"company": "Другая компания"}}, headers=H).status_code == 200
    assert answer(machine, body) == ("no_brief", None)
    assert answer(machine, topics) == ("not_approved_brief", None)
    url = "/api/admin/clients/%s/brief-public" % cid
    sha = boss.get(url).json()["full_sha"]
    assert boss.post(url + "/approve", json={"sha": sha}, headers=H).status_code == 200
    assert answer(machine, body) == ("no_plan", None)
    assert answer(machine, topics) == ("stale_brief", None)
    assert answer(machine, {**topics, "brief_sha": sha}) == ("ok", None)


def test_foreign_topic(web, db, gw, monkeypatch, machine, github):
    _, cid = ready(web, db, gw, monkeypatch)
    body = request_of(db, cid)
    assert answer(machine, {**body, "topics": ["chuzhaya-tema"]}) == ("no_topic", None)
    assert answer(machine, {**body, "topics": [*body["topics"], "chuzhaya-tema"]}) == ("no_topic", None)
    make_article(db, db.get(Client, cid), slug=body["topics"][0])  # статья по теме уже есть
    db.commit()
    assert answer(machine, body) == ("no_topic", None)


def test_rejected_topic_does_not_pass_under_slug_of_similar_one(web, db, gw, monkeypatch, machine, github):
    """Два запроса с одним slug: после отказа клиента от первого вторая тема в списке получает его slug, но в уже
    выданном plan.tsv под этим slug стоит отклоненная."""
    _, cid = ready(web, db, gw, monkeypatch, t("диван-кровать угловой"), t("шкаф купе на заказ"),
                   t("ремонт техники"))
    client = db.get(Client, cid)
    rows = gen.prepare(db, client)["rows"]
    slugs, keys = [r["slug"] for r in rows], [r["key"] for r in rows]
    monkeypatch.setattr(gen, "translit", lambda query: "tema")  # все темы плана дают один slug
    rows = gen.prepare(db, client)["rows"]
    assert [r["slug"] for r in rows] == ["tema", "tema-2", "tema-3"][:len(rows)] and len(slugs) >= 2
    body = request_of(db, cid, topics=["tema"])
    assert answer(machine, body) == ("ok", 5)
    monkeypatch.setattr(strategy_service, "_vetoes", lambda *a: {keys[0]: None})
    db.expire_all()
    assert gen.prepare(db, client)["rows"][0] == {**rows[1], "slug": "tema"}
    db.rollback()
    assert answer(machine, body) == ("no_topic", None)


def test_topic_with_a_duplicate_in_the_set_passes(web, db, gw, monkeypatch, machine, github):
    """Issue #1705: в наборе есть дубль темы, а соседнюю тему клиент отклонил. Допуск сверяет тему, а не дубль."""
    _, cid = ready(web, db, gw, monkeypatch, t("двери для гардеробной"), t("купить двери для гардеробной"),
                   t("ремонт техники"))
    row = next(r for r in gen.prepare(db, db.get(Client, cid))["rows"] if "двери" in r["primary_query"])
    body = request_of(db, cid, topics=[row["slug"]])
    key = strategy_service.st.topic_key("ремонт техники")
    monkeypatch.setattr(strategy_service, "_vetoes", lambda *a: {key: None})
    assert answer(machine, body) == ("ok", 5)


def test_month_is_exhausted_as_import_counts(web, db, gw, monkeypatch, machine, github):
    _, cid = ready(web, db, gw, monkeypatch)
    body = request_of(db, cid)
    two = request_of(db, cid, topics=[r["slug"] for r in gen.prepare(db, db.get(Client, cid))["rows"]][:2])
    assert len(two["topics"]) == 2
    msk = importer.MOSCOW
    days = [datetime(2031, 5, 1, tzinfo=msk), datetime(2031, 5, 31, 23, 59, tzinfo=msk),
            datetime(2031, 5, 9, tzinfo=msk), datetime(2031, 5, 10, tzinfo=msk),
            datetime(2031, 6, 1, tzinfo=msk), datetime(2031, 4, 30, 23, 59, tzinfo=msk)]
    for i, day in enumerate(days):
        art = make_article(db, db.get(Client, cid), slug="gotovaya-%d" % i)
        art.publish_after = day
    db.commit()
    assert answer(machine, body) == ("ok", 1)
    assert answer(machine, two) == ("capped", 1)
    assert answer(machine, {**body, "month": "2031-06"}) == ("ok", 4)
    art = make_article(db, db.get(Client, cid), slug="gotovaya-9")
    art.publish_after = days[0]
    db.commit()
    assert answer(machine, body) == ("capped", 0)
    art.withdrawn_at = datetime.now(UTC)  # снятая место освобождает
    db.commit()
    assert answer(machine, body) == ("ok", 1)
    assert answer(machine, {**body, "month": "2020-01"}) == ("capped", 0)  # прошедший месяц импорт не примет


def test_month_left_agrees_with_import_rule(web, db, gw, monkeypatch):
    """Одно число на двоих: сколько мест назвал допуск, столько статей подряд пропускает правило импорта."""
    _, cid = ready(web, db, gw, monkeypatch)
    now = datetime.now(UTC)

    class Parsed:
        date, publish_after, slug = date(2031, 5, 3), datetime(2031, 5, 3, tzinfo=importer.MOSCOW), "novaya"

    for i in range(6):
        left = importer.month_left(db, cid, 2031, 5, now=now)
        assert left == max(0, 5 - i)
        assert (importer.month_cap_reason(db, cid, Parsed, now=now) == "") is (left > 0)
        make_article(db, db.get(Client, cid), slug="gotovaya-%d" % i).publish_after = Parsed.publish_after
        db.flush()
    db.execute(text("UPDATE client SET strategy_month_override = NULL, strategy_month_override_reason = NULL, "
                    "strategy_month_override_at = NULL WHERE id = :i"), {"i": cid})
    assert importer.month_left(db, cid, 2031, 5, now=now) is None  # тарифа и исключения нет: потолка нет


def test_unpaid_service_is_refused(web, db, gw, monkeypatch, machine, github):
    _, cid = ready(web, db, gw, monkeypatch)
    body = request_of(db, cid)
    topics = {"kind": "topics", "client": body["client"], "brief_sha": body["brief_sha"]}
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    assert answer(machine, body) == ("no_plan", None)
    assert answer(machine, topics) == ("work_unavailable", None)


def test_after_term_slots_limit_month(web, db, gw, monkeypatch):
    _, cid = ready(web, db, gw, monkeypatch)
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    monkeypatch.setattr(importer.service_package, "after_term_slots", lambda *a, **k: 2)
    assert importer.month_left(db, cid, 2031, 5, now=datetime.now(UTC)) == 2


def test_unknown_and_public_client(web, db, gw, monkeypatch, machine, github):
    _, cid = ready(web, db, gw, monkeypatch)
    body = request_of(db, cid)
    topics = {"kind": "topics", "client": body["client"], "brief_sha": body["brief_sha"]}
    assert answer(machine, {**body, "client": "net-takogo"}) == ("no_client", None)
    assert answer(machine, {**topics, "client": "net-takogo"}) == ("no_client", None)
    db.execute(text("UPDATE client SET slug = slug || '-x' WHERE slug = 'echo-ai'"))
    db.execute(text("UPDATE client SET slug = 'echo-ai' WHERE id = :i"), {"i": cid})
    db.commit()
    assert answer(machine, {**body, "client": "echo-ai"}) == ("no_plan", None)
    assert answer(machine, {**topics, "client": "echo-ai"}) == ("public_client", None)


def test_topics_admission(web, db, gw, monkeypatch, machine, github):
    _, cid = ready(web, db, gw, monkeypatch)
    body = request_of(db, cid)
    topics = {"kind": "topics", "client": body["client"], "brief_sha": body["brief_sha"]}
    before = counts(db)
    assert answer(machine, topics) == ("ok", None)
    assert counts(db) == before
    assert answer(machine, {**topics, "brief_sha": SHA0}) == ("stale_brief", None)
    db.execute(text("UPDATE client SET site_off_at = now() WHERE id = :id"), {"id": cid})
    db.commit()
    assert answer(machine, topics) == ("service_hold", None)
    assert answer(machine, body) == ("service_hold", None)


@pytest.mark.parametrize("status, articles", [("new", "service_hold"), ("approved", "service_hold"),
                                              ("done", "deletion_pending"), ("withdrawn", "ok")])
def test_deletion_request_blocks_both(status, articles, web, db, gw, monkeypatch, machine, github):
    _, cid = ready(web, db, gw, monkeypatch)
    body = request_of(db, cid)
    topics = {"kind": "topics", "client": body["client"], "brief_sha": body["brief_sha"]}
    db.add(DeletionRequest(client_id=cid, client_ref=str(cid), status=status,
                           executed_at=datetime.now(UTC) if status == "done" else None))
    db.commit()
    assert answer(machine, body)[0] == articles
    assert answer(machine, topics)[0] == ("ok" if articles == "ok" else "deletion_pending")


def test_two_clients_do_not_mix(web, db, gw, monkeypatch, machine, github):
    """Остановка соседа допуск не меняет, план и бриф соседа по имени другого клиента не подходят."""
    _, cid = ready(web, db, gw, monkeypatch)
    body = request_of(db, cid)
    other = db.scalar(select(Client).where(Client.id != cid).limit(1))
    if other is None:
        other = Client(name="Сосед", slug="sosed-ru")
        db.add(other)
    other.slug, other.status = "sosed-ru", "active"
    db.commit()
    assert answer(machine, {**body, "client": "sosed-ru"})[0] in ("no_brief", "no_plan")
    other.status = "suspended"
    db.commit()
    assert answer(machine, body) == ("ok", 5)


def test_database_failure_is_not_ok(machine, github, caplog, monkeypatch):
    def broken(*a):
        raise OperationalError("SELECT секретный-клиент", {"slug": "shop-ru"}, Exception("нет базы"))

    monkeypatch.setattr(author_admission, "decide", broken)
    app.dependency_overrides[get_db] = lambda: None
    try:
        with caplog.at_level(logging.INFO):
            r = ask(machine, TOPICS_BODY)
    finally:
        app.dependency_overrides.pop(get_db)
    assert r.status_code == 503 and r.json() == {"error": "unavailable"}
    assert "shop-ru" not in caplog.text and "секретный" not in caplog.text
    assert "db_error=OperationalError" in caplog.text
