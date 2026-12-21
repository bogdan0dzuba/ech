import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, count, sign_in
from sqlalchemy import select, text

from echo_api import brief as brief_svc
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import Brief

H = {"Origin": ORIGIN}


def test_empty_brief(web, db, gw):
    assert web.get("/api/brief").status_code == 401
    sign_in(web)
    assert web.get("/api/brief").json() == {"data": {}, "updated_at": None}


def test_save_in_parts_and_clear(web, db, gw):
    sign_in(web)
    r = web.put("/api/brief", json={"data": {"company": " ВентПром ", "goal": "Заявки"}}, headers=H)
    assert r.status_code == 200 and r.json()["data"] == {"company": "ВентПром", "goal": "Заявки"}
    assert r.json()["updated_at"]
    r = web.put("/api/brief", json={"data": {"services": "Монтаж вентиляции", "goal": ""}}, headers=H)
    assert r.json()["data"] == {"company": "ВентПром", "services": "Монтаж вентиляции"}  # цель очищена, остальное цел
    assert web.get("/api/brief").json()["data"] == r.json()["data"]
    assert count(db, Brief) == 1


@pytest.mark.parametrize(
    "body,error",
    [
        ({"nope": "x"}, "unknown_field"),
        ({"client_id": "x"}, "unknown_field"),
        ({"company": "x" * 5001}, "too_long"),
        ({"contact_phone": "1" * 51}, "too_long"),
        ({"facts": "x" * 5001}, "too_long"),
    ],
)
def test_invalid_brief_rejected(web, db, gw, body, error):
    sign_in(web)
    r = web.put("/api/brief", json={"data": body}, headers=H)
    assert r.status_code == 422 and r.json()["error"] == error
    assert count(db, Brief) == 0


def test_error_names_field_and_limit(web, db, gw):
    """Отказ называет поле и предел: кабинет пишет «в поле такое-то не больше N знаков», а не «проверьте данные»."""
    sign_in(web)
    r = web.put("/api/brief", json={"data": {"price_note": "x" * 2001}}, headers=H)
    assert r.status_code == 422 and r.json() == {"error": "too_long", "field": "price_note", "limit": 2000}
    r = web.put("/api/brief", json={"data": {"channels": "telegram"}}, headers=H)
    assert r.status_code == 422 and r.json() == {"error": "bad_value", "field": "channels"}
    r = web.put("/api/brief", json={"data": {"nope": "x"}}, headers=H)  # имя чужое: в ответ не отражается
    assert r.status_code == 422 and r.json() == {"error": "unknown_field"}


def test_long_company_text_with_paragraphs_is_saved(web, db, gw):
    """Описание компании в несколько абзацев с нумерацией (обращение владельца 17.12: предел 200 не давал сохранить)."""
    sign_in(web)
    item = "{}. Услуга {}: подробное описание на пару предложений, чтобы текст был живым."
    text = "\n\n".join(item.format(i, i) for i in range(1, 13)) * 2
    assert 1500 < len(text) <= 5000
    r = web.put("/api/brief", json={"data": {"company": text, "services": text, "regions": "Россия"}}, headers=H)
    assert r.status_code == 200 and r.json()["data"]["company"] == text.strip()
    assert web.get("/api/brief").json()["data"]["company"] == text.strip()


def test_limits_match_web_contract():
    """Пределы длины в кабинете (limit у поля) те же, что на сервере: иначе кабинет пропустит лишнее."""
    import re
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "web/src/brief-fields.ts"
    if not path.exists():
        pytest.skip("нет каталога web (сборка только приложения)")
    ts = path.read_text(encoding="utf-8")
    web_limits = {m.group(1): int(m.group(2)) for m in re.finditer(r'\{ id: "(\w+)", label:.*?limit: (\d+) \},', ts)}
    assert set(web_limits) == set(brief_svc.FIELDS)
    for field in brief_svc.FIELDS:
        assert web_limits[field] == brief_svc.LIMITS.get(field, brief_svc.DEFAULT_LIMIT), field
    assert int(re.search(r"BRIEF_TOTAL_LIMIT = (\d+)", ts).group(1)) == brief_svc.MAX_TOTAL


def test_lone_surrogate_rejected_not_500(web, db, gw):
    sign_in(web)
    raw = b'{"data": {"facts": "a\\ud800b"}}'  # корректный JSON с одиночным суррогатом, httpx его не закодирует сам
    r = web.put("/api/brief", content=raw, headers={**H, "Content-Type": "application/json"})
    assert r.status_code == 422 and r.json() == {"error": "bad_value", "field": "facts"}
    assert count(db, Brief) == 0


def test_bad_shapes(web, db, gw):
    sign_in(web)
    for payload in ({}, {"data": []}, {"data": {"company": 5}}, {"data": {"company": None}}, "x"):
        r = web.put("/api/brief", json=payload, headers=H)
        assert r.status_code == 422 and r.json() == {"error": "invalid_request"}, payload


def test_total_size_limit(web, db, gw):
    sign_in(web)
    fields = ["services", "audience", "regions", "competitors", "tone", "banned_words", "facts", "goal"]
    ok = {f: "я" * 5000 for f in fields}  # 40000 знаков: ровно предел
    assert web.put("/api/brief", json={"data": ok}, headers=H).status_code == 200
    r = web.put("/api/brief", json={"data": {"company": "еще"}}, headers=H)
    assert r.status_code == 422 and r.json() == {"error": "too_large", "limit": 40000}


def test_control_characters_removed(web, db, gw):
    sign_in(web)
    r = web.put("/api/brief", json={"data": {"facts": "a\x00b\x07c\r\nстрока\x1b"}}, headers=H)
    assert r.json()["data"]["facts"] == "abc\nстрока"


def test_brief_needs_session_and_origin(web, db, gw):
    assert web.put("/api/brief", json={"data": {}}, headers=H).status_code == 401
    sign_in(web)
    assert web.put("/api/brief", json={"data": {"company": "A"}}).status_code == 403


def test_briefs_are_isolated(web, db, gw):
    sign_in(web)
    web.put("/api/brief", json={"data": {"company": "Клиент А", "contact_email": "a@example.ru"}}, headers=H)
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    assert other.get("/api/brief").json() == {"data": {}, "updated_at": None}
    other.put("/api/brief", json={"data": {"company": "Клиент Б"}}, headers=H)
    assert web.get("/api/brief").json()["data"]["company"] == "Клиент А"
    assert other.get("/api/brief").json()["data"] == {"company": "Клиент Б"}
    assert len(db.scalars(select(Brief)).all()) == 2


def test_cloud_view_excludes_personal_data():
    data = {f: "значение" for f in brief_svc.FIELDS}
    cloud = brief_svc.cloud_view(data)
    assert not set(cloud) & {"contact_name", "contact_phone", "contact_email"}
    assert set(cloud) == set(brief_svc.FIELDS) - brief_svc.PII_FIELDS
    assert brief_svc.cloud_view({"new_field": "x", "company": "A", "goal": ""}) == {"company": "A"}  # белый список


def test_fields_match_web_contract():
    import re
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "web/src/api/types.ts"
    if not path.exists():
        pytest.skip("нет каталога web (сборка только приложения)")
    ts = path.read_text(encoding="utf-8")
    block = re.search(r"BRIEF_FIELDS = \[(.*?)\] as const", ts, re.S).group(1)
    assert tuple(re.findall(r'"(\w+)"', block)) == brief_svc.FIELDS


def test_brief_is_stored_as_jsonb(db):
    kind = db.execute(
        text("SELECT data_type FROM information_schema.columns WHERE table_name = 'brief' AND column_name = 'data'")
    ).scalar()
    assert kind == "jsonb"


def test_first_save_race_is_retried(db, monkeypatch):
    """Два первых сохранения подряд: соседний запрос вставил строку анкеты между нашим чтением и вставкой. Вставка идет
    в точке сохранения (brief.locked): откатывается только она, строка читается заново, обе правки на месте, а прочее,
    сделанное в той же транзакции до записи анкеты (черновик «О компании», журнал), не теряется."""
    from echo_api.database import session_factory
    from echo_api.models import AppUser, AuditLog, Client

    client = Client(name="K", slug="c-race")
    user = AppUser(yandex_uid="9", yandex_login="u", display_name="U")
    db.add_all([client, user])
    db.commit()
    real_nested = db.begin_nested
    calls = {"n": 0}

    def nested():
        calls["n"] += 1
        if calls["n"] == 1:
            with session_factory()() as other:  # соседний запрос успел вставить и зафиксировать
                other.add(Brief(client_id=client.id, data={"company": "Первый"}))
                other.commit()
        return real_nested()

    monkeypatch.setattr(db, "begin_nested", nested)
    db.add(AuditLog(client_id=client.id, actor_role="client", action="test.before"))  # работа той же транзакции
    db.flush()
    row = brief_svc.save(db, client.id, user.id, {"goal": "Заявки"})
    assert calls["n"] == 1
    assert row.data == {"company": "Первый", "goal": "Заявки"}  # обе правки на месте
    db.expire_all()
    assert db.get(Brief, client.id).data == {"company": "Первый", "goal": "Заявки"}
    assert db.scalar(select(AuditLog.action).where(AuditLog.client_id == client.id)) == "test.before"


def test_view_returns_only_known_fields(db):
    from echo_api.models import Client

    client = Client(name="K", slug="c-view")
    db.add(client)
    db.commit()
    db.add(Brief(client_id=client.id, data={"company": "A", "legacy": "old"}))
    db.commit()
    assert brief_svc.view(brief_svc.get(db, client.id))["data"] == {"company": "A"}
