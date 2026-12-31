"""Исполнение удаления данных клиента (Issue #627, PR 2 плана, docs/DATA-DELETION.md, разделы 3 и 5, решение 139).

Таблица правил по метаданным, порядок без каскада, сухой прогон, исполнение под флагом, окно, сверка с планом,
заглушка, люди, обезличивание журналов, акт только шифротекстом, отзыв доступов при одобрении. Реальных данных нет:
все строки создает тест в одноразовой базе.
"""
import hashlib
import json
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from helpers import ORIGIN, sign_in, stable_text
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session
from test_tg_channel import blocked

from echo_api import client_delete as cd
from echo_api import client_slug, connections, crypto, service_hold
from echo_api import deletion_routes as dr
from echo_api.database import Base
from echo_api.deletion_revoke import Gateways
from echo_api.deletion_rules import (
    ACTIONS,
    DELETE,
    DELETE_ORDER,
    DELETION_RULES,
    FINANCE_DELETE,
    KEEP_FINANCE,
    KEEP_PROOF,
    NOT_CLIENT_DATA,
    PERSON,
    PERSON_ORDER,
)
from echo_api.finance.models import ClientPayment, FinCounterpartyRule
from echo_api.main import app
from echo_api.models import (
    AccessGrant,
    AppUser,
    AuditLog,
    Brief,
    BriefExport,
    Client,
    Connection,
    Consent,
    DeletionRequest,
    EmailChallenge,
    Membership,
    NotifyChat,
    PlatformAuditLog,
    PlatformSetting,
    Site,
    SupportSession,
    UserSession,
    VkChannelAccess,
)

H = {"Origin": ORIGIN}


def _all_tables():
    """Все таблицы моделей: echo_api.main импортирует все модули с моделями (как в test_merge_rules)."""
    return Base.metadata.tables


# ------------------------------------------------------------------ таблица правил по метаданным


def test_deletion_rules_cover_every_table():
    """Новая таблица без правила роняет тест: данные клиента не могут молча пережить исполнение."""
    tables = set(_all_tables())
    assert tables - set(DELETION_RULES) == set(), "нет правила удаления (echo_api/deletion_rules.py)"
    assert set(DELETION_RULES) - tables == set(), "правило для несуществующей таблицы"
    assert all(r.action in ACTIONS and r.group and r.what for r in DELETION_RULES.values())


def test_delete_order_is_explicit_and_children_first():
    tables = _all_tables()
    deletes = {n for n, r in DELETION_RULES.items() if r.action == DELETE}
    assert set(DELETE_ORDER) | set(FINANCE_DELETE) == deletes
    assert len(DELETE_ORDER) + len(FINANCE_DELETE) == len(deletes)
    assert not set(DELETE_ORDER) & set(FINANCE_DELETE) and all(n.startswith("finance.") for n in FINANCE_DELETE)
    for name in DELETE_ORDER + FINANCE_DELETE:
        if name == "audit_proposal":
            assert {fk.target_fullname for fk in tables[name].foreign_keys} == {"audit_report.id"}
        elif name in ("sales_note", "audit_mail"):  # проекта в ней нет, только заявка
            assert "report_id" in tables[name].c
        else:
            assert "client_id" in tables[name].c, name
    pos = {n: i for i, n in enumerate(DELETE_ORDER)}
    for name in DELETE_ORDER:
        for fk in tables[name].foreign_keys:
            parent = fk.column.table.fullname
            if parent in pos and parent != name:
                assert pos[name] < pos[parent], "%s должна удаляться раньше %s (иначе каскад)" % (name, parent)
    persons = {n for n, r in DELETION_RULES.items() if r.action == PERSON}
    assert set(PERSON_ORDER) == persons and PERSON_ORDER[-1] == "app_user"


def test_every_cascade_reference_has_a_deliberate_rule():
    """Каскад на клиента: строки обязаны удаляться явно (иначе они остались бы у заглушки). Каскад на человека:
    данные человека, членство, вход поддержки или служебная таблица админов. RESTRICT только у денег."""
    for name, t in _all_tables().items():
        for fk in t.foreign_keys:
            target = fk.column.table.name
            rule = DELETION_RULES[name].action
            if target == "client" and fk.ondelete == "CASCADE":
                assert rule == DELETE, name
            if target == "client" and fk.ondelete == "RESTRICT":
                assert rule == KEEP_FINANCE, name
            if target == "app_user" and fk.ondelete == "CASCADE":
                assert rule in (PERSON, DELETE, NOT_CLIENT_DATA), name
    assert DELETION_RULES["deletion_request"].action == KEEP_PROOF


# ------------------------------------------------------------------ мир для исполнения

AT = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)


@pytest.fixture
def world(db, tmp_path, monkeypatch):
    """Клиент A (удаляется) и сосед B. У A владелец (только в A), участник, который состоит и в B, данные во многих
    таблицах, оплата; одобренная заявка: подана 10 дней назад, одобрена 8 дней назад (окно открыто)."""
    a = Client(name="Иван Петров ИП", slug="ivan-petrov")
    b = Client(name="Сосед", slug="sosed")
    owner = AppUser(email="ivan@example.com", display_name="Иван Петров")
    both = AppUser(email="maria@example.com", display_name="Мария")
    admin = AppUser(email="admin@echo.test", display_name="Админ", platform_role="admin")
    for c in (a, b):  # исключение из тарифа со свободной причиной (З3, 0077): у удаляемого стирается, у соседа цело
        c.strategy_month_override, c.strategy_month_override_reason = 3, "причина %s" % c.slug
        c.strategy_month_override_at = AT
    db.add_all([a, b, owner, both, admin])
    db.flush()
    db.add_all([Membership(user_id=owner.id, client_id=a.id, role="owner"),
                Membership(user_id=both.id, client_id=a.id, role="member"),
                Membership(user_id=both.id, client_id=b.id, role="owner")])
    for c in (a, b):
        db.add_all([Site(client_id=c.id, url="https://%s.ru" % c.slug), Brief(client_id=c.id, data={"x": c.slug}),
                    AuditLog(client_id=c.id, actor_role="client", action="brief.save"),
                    SupportSession(admin_user_id=admin.id, client_id=c.id,
                                   token_hash=uuid.uuid4().bytes * 2, reason="причина %s" % c.slug,
                                   expires_at=AT, ended_at=AT - timedelta(days=1)),
                    NotifyChat(client_id=c.id, tg_chat_id=-100 if c is a else -200, chat_type="group")])
        db.add(BriefExport(client_id=c.id, client_ref=str(c.id), sha="0" * 64, schema_version=1, fields=["name"],
                           recipient="ech-content", path="content/%s/brief-public.md" % c.slug))
        db.add(PlatformAuditLog(actor_role="admin", action="support.start", object_id=str(c.id),
                                detail={"reason": "текст %s" % c.slug}))
        db.add(PlatformAuditLog(actor_role="admin", action="payment.create", object_id=str(uuid.uuid4()),
                                detail={"client_id": str(c.id), "overlap": False}))
        db.add(FinCounterpartyRule(client_id=c.id, match_inn="7700000000", match_name="ООО %s" % c.slug))
        db.add(ClientPayment(client_id=c.id, amount_minor=150000, paid_on=date(2026, 12, 1),
                             period_from=date(2026, 12, 1), period_to=date(2026, 12, 31), note="оплата"))
    db.add(PlatformAuditLog(actor_role="admin", action="client.slug", object_id=str(a.id),
                            detail={"old": "old-slug", "new": "ivan-petrov"}))
    db.add(BriefExport(client_id=a.id, client_ref=str(a.id), sha="1" * 64, schema_version=1, fields=["name"],
                       recipient="ech", path="content/old-slug/brief-public.md"))
    db.add_all([Consent(user_id=owner.id, kind="pd", version="1"), Consent(user_id=both.id, kind="pd", version="1"),
                UserSession(user_id=owner.id, token_hash=uuid.uuid4().bytes * 2, expires_at=AT),
                AccessGrant(kind="signup", identity="email:ivan@example.com"),
                AccessGrant(kind="signup", identity="email:maria@example.com"),
                EmailChallenge(purpose="login", email="ivan@example.com", flow_hash=uuid.uuid4().bytes * 2,
                               code_hash=b"c" * 32, ip_hash=b"i" * 16, expires_at=AT)])
    db.add(Connection(client_id=a.id, provider="yandex", provider_uid="1", status="active",
                      access_token_enc=crypto.encrypt("ya-token", a.id, "yandex", "access")))
    req = DeletionRequest(client_id=a.id, client_ref=str(a.id), requested_by=owner.id, status="approved",
                          created_at=AT - timedelta(days=10), decided_at=AT - timedelta(days=8), note="заметкаадмина")
    db.add(req)
    db.add(DeletionRequest(client_id=a.id, client_ref=str(a.id), status="declined", note="причина отказа",
                           created_at=AT - timedelta(days=40), decided_at=AT - timedelta(days=39)))
    db.commit()
    key = tmp_path / "owner.key"
    subprocess.run(["age-keygen", "-o", str(key)], check=True, capture_output=True)
    recipient = subprocess.run(["age-keygen", "-y", str(key)], check=True, capture_output=True, text=True).stdout
    monkeypatch.setenv(cd.PLANS_DIR_ENV, str(tmp_path / "plans"))
    monkeypatch.setenv(cd.ACTS_DIR_ENV, str(tmp_path / "acts"))
    monkeypatch.setenv(cd.RECIPIENT_ENV, recipient.strip())
    monkeypatch.setenv(cd.FLAG_ENV, "1")
    return {"a": a.id, "b": b.id, "owner": owner.id, "both": both.id, "req": req.id, "key": key,
            "acts": tmp_path / "acts", "ref": str(a.id)}


class FakeTelegram:
    def __init__(self):
        self.left = []

    def call(self, method, payload):
        from echo_api.telegram_publisher import OK, Reply
        self.left.append((method, payload["chat_id"]))
        return Reply(OK, result=True)


def gw():
    return Gateways(google=object(), wordpress=object(), repo=object(), telegram=FakeTelegram())


def run_apply(db, w, **kw):
    if not db.get(DeletionRequest, w["req"]).revoke_state:
        cd.revoke(db, w["ref"], gw=kw.pop("gw", gw()), at=AT - timedelta(minutes=6))
    cd.dry_run(db, w["ref"], at=AT - timedelta(minutes=5))
    return cd.apply(db, w["ref"], backup_at=AT - timedelta(minutes=10), at=AT, **kw)


def n(db, model, **where):
    q = select(func.count()).select_from(model)
    for k, v in where.items():
        q = q.where(getattr(model, k) == v)
    return db.scalar(q)


def decrypt(w, path):
    return subprocess.run(["age", "-d", "-i", str(w["key"]), str(path)], check=True, capture_output=True).stdout


# ------------------------------------------------------------------ сухой прогон


def test_dry_run_counts_only_and_changes_nothing(db, world, tmp_path):
    plan = cd.dry_run(db, world["ref"], at=AT)
    t = plan["counts"]["tables"]
    assert t["site"] == 1 and t["brief"] == 1 and t["audit_log"] == 1 and t["support_session"] == 1
    assert t["membership"] == 2 and t["app_user"] == 1 and t["consent"] == 1 and t["access_grant"] == 1
    assert t["brief_export"] == 2 and t["platform_audit_log"] == 2 and t["deletion_request"] == 2
    assert t["finance.client_payment"] == 1 and t["finance.fin_counterparty_rule"] == 1
    assert plan["counts"]["people"] == {"delete": 1, "membership_only": 1}
    text = json.dumps(plan, ensure_ascii=False) + (tmp_path / "plans" / ("%s.json" % world["req"])).read_text()
    for secret in ("ivan", "Иван", "maria", "example.com", "petrov", "old-slug"):
        assert secret not in text
    db.expire_all()
    assert n(db, Site) == 2 and n(db, AppUser) == 3 and db.get(Client, world["a"]).status is None


# ------------------------------------------------------------------ исполнение


def test_apply_is_off_without_flag(db, world, monkeypatch):
    monkeypatch.delenv(cd.FLAG_ENV)
    with pytest.raises(cd.DeleteError) as e:
        run_apply(db, world)
    assert e.value.code == "disabled"
    monkeypatch.setenv(cd.FLAG_ENV, "true")  # только «1»
    with pytest.raises(cd.DeleteError):
        run_apply(db, world)
    db.expire_all()
    assert n(db, Site) == 2 and n(db, Connection) == 1


def test_apply_forgets_unaccepted_articles_of_client(db, world):
    """Записи о статьях, не принятых при запрете публикатора (решение 1259), уходят с клиентом, в том числе под
    прежним slug; записи соседа остаются."""
    from echo_api.models import RestoreUnaccepted
    from echo_api.publishing import restore_guard as rg

    rg.hold(db, AT, window_from=AT)
    rg.record_unaccepted(db, {("ivan-petrov", "odna"), ("old-slug", "dve"), ("sosed", "odna")}, AT)
    db.commit()
    run_apply(db, world)
    assert db.scalars(select(RestoreUnaccepted.key)).all() == [rg.article_key("sosed", "odna")]


def test_apply_deletes_client_keeps_neighbor_and_money(db, world):
    db.get(Client, world["a"]).referred_by = world["both"]
    db.get(Client, world["a"]).dzen_url = "https://dzen.ru/kuhni"
    db.get(Client, world["a"]).social_chosen = "tg,dzen"
    db.commit()
    out = run_apply(db, world)
    db.expire_all()
    a, b = world["a"], world["b"]
    for model in (Site, Brief, AuditLog, SupportSession, NotifyChat, Connection, Membership):
        assert n(db, model, client_id=a) == 0, model
        assert model is Connection or n(db, model, client_id=b) >= 1, model  # сосед не тронут
    assert out["residual"] == {} and out["tables"]["site"] == 1
    stub = db.get(Client, a)
    assert stub.status == "deleted" and stub.slug.startswith("deleted-") and "Иван" not in stub.name
    assert stub.dzen_url is None and stub.social_chosen is None
    assert stub.referred_by is None  # кто привел клиента (Issue #1671)
    assert (stub.strategy_month_override, stub.strategy_month_override_reason, stub.strategy_month_override_at) == (
        None, None, None)
    assert db.get(Client, b).strategy_month_override_reason == "причина sosed"
    assert db.get(AppUser, world["owner"]) is None  # владелец был только в A
    assert db.get(AppUser, world["both"]) is not None  # участник состоит в B: уходит только членство в A
    assert n(db, Membership, user_id=world["both"], client_id=b) == 1
    assert n(db, Consent) == 1 and n(db, UserSession) == 0 and n(db, EmailChallenge) == 0
    assert db.scalars(select(AccessGrant.identity)).all() == ["email:maria@example.com"]
    assert n(db, ClientPayment, client_id=a) == 1 and n(db, ClientPayment, client_id=b) == 1  # деньги хранятся
    assert n(db, FinCounterpartyRule, client_id=a) == 0 and n(db, FinCounterpartyRule, client_id=b) == 1
    paths = dict(db.execute(select(BriefExport.sha, BriefExport.path).where(BriefExport.client_ref == str(a))).all())
    assert all("ivan-petrov" not in p and "old-slug" not in p and stub.slug in p for p in paths.values())
    assert db.scalar(select(BriefExport.path).where(BriefExport.client_id == b)) == "content/sosed/brief-public.md"
    pal = db.scalars(select(PlatformAuditLog).order_by(PlatformAuditLog.id)).all()
    # имена A не освобождаются без следа (решение 825): только sha256 имени, без объекта и без самого имени
    released = {r.detail["sha"] for r in pal if r.action == client_slug.RELEASED}
    assert released == {client_slug.released_sha("ivan-petrov"), client_slug.released_sha("old-slug")}
    assert all(r.object_id == "" and set(r.detail) == {"sha"} for r in pal if r.action == client_slug.RELEASED)
    kept = [r for r in pal if r.detail and r.action not in ("deletion.executed", client_slug.RELEASED)]
    # у соседа все цело; у A подробности остались только у ввода оплаты (ПДн нет, деньги хранятся)
    assert sorted((r.action, r.object_id == str(b) or r.detail.get("client_id") == str(b)) for r in kept) == [
        ("payment.create", False), ("payment.create", True), ("support.start", True)]
    assert sorted(r.action for r in pal if r.detail == {}) == ["client.slug", "support.start"]  # подробности A стерты
    executed = [r for r in pal if r.action == "deletion.executed"]
    assert len(executed) == 1 and executed[0].object_id == str(a)
    assert executed[0].detail == {"request_id": str(world["req"])}
    req = db.get(DeletionRequest, world["req"])
    assert req.status == "done" and req.executed_at == AT and req.note is None
    assert all(r.note is None for r in db.scalars(select(DeletionRequest).where(DeletionRequest.client_id == a)))
    assert cd.verify(db, str(a))["ok"] is True
    assert service_hold.service_hold(db, a) == service_hold.DELETED  # заглушку не обрабатывает ни один процесс


def test_apply_deletes_a_person_whose_login_was_closed_before(db, world):
    """Клиент входил в проект, ему закрыли вход: его аккаунт, почта и приглашение уходят вместе с проектом (#1689)."""
    gone, busy = (AppUser(email="%s@example.com" % x, display_name=x) for x in ("gone", "busy"))
    db.add_all([gone, busy])
    db.flush()
    db.add(Membership(user_id=busy.id, client_id=world["b"], role="member"))
    for u in (gone, busy):
        db.add_all([AuditLog(client_id=world["a"], actor_user_id=u.id, actor_role="client", action="client.joined"),
                    AccessGrant(kind="client_invite", identity="email:" + u.email, label=u.email, used_by=u.id,
                                used_at=AT, expires_at=AT, invited_client_id=world["a"])])
    foreign = [AppUser(email="%s@example.com" % x, display_name=x) for x in ("left-b", "came-b")]
    db.add_all(foreign)  # у соседа тоже закрыли вход: одного помнит журнал, другого приглашение
    db.flush()
    db.add_all([AuditLog(client_id=world["b"], actor_user_id=foreign[0].id, actor_role="client",
                         action="client.joined"),
                AccessGrant(kind="client_invite", identity="email:x@example.com", label="x", used_by=foreign[1].id,
                            used_at=AT, expires_at=AT, invited_client_id=world["b"])])
    db.commit()
    ids, theirs = (gone.id, busy.id), [u.id for u in foreign]
    out = run_apply(db, world)
    db.expire_all()
    assert (db.get(AppUser, ids[0]), db.get(AppUser, ids[1]) is not None) == (None, True)
    assert out["residual"] == {} and out["tables"]["app_user"] == 2
    assert all(db.get(AppUser, x) is not None for x in theirs)
    assert db.scalars(select(AccessGrant.label).where(AccessGrant.kind == "client_invite")).all() == ["x"]
    assert cd.verify(db, world["ref"])["ok"] is True


def test_apply_deletes_company_profile_rows_and_keeps_neighbor(db, world):
    """«О компании» (решение 935): запуски, факты, черновик, предложения и журнал подтверждений уходят с клиентом."""
    from echo_api.models import (
        CompanyProfileChange,
        CompanyProfileConfirm,
        CompanyProfileDraft,
        CompanyProfileFact,
        CompanyProfileRun,
    )

    for cid in (world["a"], world["b"]):
        site = db.scalar(select(Site).where(Site.client_id == cid))
        run = CompanyProfileRun(client_id=cid, site_id=site.id, host="h.ru", trigger="start")
        db.add(run)
        db.flush()
        db.add_all([
            CompanyProfileFact(run_id=run.id, client_id=cid, field="services", kind="service", value="Ремонт",
                               quote="Ремонт", page_path="/uslugi", rule="list_item"),
            CompanyProfileDraft(client_id=cid, host="h.ru"),
            CompanyProfileChange(client_id=cid, run_id=run.id, field="services", action="add", new_text="Ремонт"),
            CompanyProfileConfirm(client_id=cid, fields=["services"]),
        ])
    db.commit()
    out = run_apply(db, world)
    db.expire_all()
    for model in (CompanyProfileRun, CompanyProfileFact, CompanyProfileDraft, CompanyProfileChange,
                  CompanyProfileConfirm):
        assert n(db, model, client_id=world["a"]) == 0, model
        assert n(db, model, client_id=world["b"]) == 1, model
    assert out["residual"] == {} and out["tables"]["company_profile_fact"] == 1


def test_act_is_only_ciphertext_and_has_no_personal_values(db, world):
    out = run_apply(db, world)
    files = sorted(world["acts"].iterdir())
    assert [f.name for f in files] == sorted(x["name"] for x in out["files"])
    assert all(f.name.endswith(".age") for f in files)
    for f in files:
        raw = f.read_bytes()
        assert raw.startswith(b"age-encryption.org/v1") and b"ivan" not in raw
        assert (f.stat().st_mode & 0o777) == 0o600
    assert (world["acts"].stat().st_mode & 0o777) == 0o700
    act = json.loads(decrypt(world, next(f for f in files if f.name.endswith(".json.age"))))
    plain = decrypt(world, next(f for f in files if f.name.endswith(".txt.age"))).decode()
    assert act["request_id"] == str(world["req"]) and act["client_ref"] == world["ref"]
    assert {c["table"]: c["rows"] for c in act["categories"]}["site"] == 1
    assert [e["action"] for e in act["journal"]] == ["brief.save", "notify.unlink", "deletion.revoke",
                                                      "support.view", "deletion.executed"]
    assert act["revoke"]["yandex"] == "erased_client_must_revoke" and act["revoke"]["telegram"]["left"] == 1
    assert "АКТ" in plain and str(world["req"]) in plain
    for shown in (json.dumps(act, ensure_ascii=False), plain):
        for secret in ("ivan", "Иван", "maria", "example.com", "petrov", "old-slug", "причина", "заметкаадмина"):
            assert secret not in shown, secret


def test_act_names_people_by_hash_and_keeps_consent_facts(db, world):
    """Приказ № 179, п. 3 (Issue #627, В5 и В6): человека в акте находят по хешу названного им адреса."""
    contact = db.get(Client, world["a"])
    contact.contact_name, contact.contact_email, contact.contact_phone = "Анна", "buh@example.com", "+79990001122"
    db.commit()
    run_apply(db, world)
    [path] = [f for f in world["acts"].iterdir() if f.name.endswith(".json.age")]
    act = json.loads(decrypt(world, path))
    [person] = act["subject"]["people"]  # участник с другим клиентом не уничтожен и в акте не назван
    assert person["user_id"] == str(world["owner"])
    assert person["identity_sha256"] == [hashlib.sha256(b"email:ivan@example.com").hexdigest()]
    assert [(c["kind"], c["version"]) for c in person["consents"]] == [("pd", "1")]
    assert act["subject"]["contact_sha256"] == hashlib.sha256(b"email:buh@example.com").hexdigest()
    assert act["subject"]["contact_fields"] == ["имя", "почта", "телефон"]
    assert "Анна" not in json.dumps(act, ensure_ascii=False) and "9990001122" not in json.dumps(act)
    assert "ОГРНИП" in act["operator"] and act["system"] and all(k["why"] for k in act["kept"])
    assert {k["table"]: k["rows"] for k in act["kept"]}["finance.client_payment"] == 1


def test_paper_act_says_what_was_erased_and_what_is_kept(db, world):
    db.get(Client, world["a"]).contact_email = "buh@example.com"
    nameless = AppUser(yandex_uid="5", yandex_login="_", display_name="Без адреса")  # ключ не построить
    db.add(nameless)
    db.flush()
    nameless_id = str(nameless.id)
    db.add(Membership(user_id=nameless.id, client_id=world["a"], role="member"))
    db.commit()
    run_apply(db, world)
    [path] = [f for f in world["acts"].iterdir() if f.name.endswith(".txt.age")]
    lines = decrypt(world, path).decode().splitlines()

    def has(*parts):
        return any(all(p in line for p in parts) for line in lines)

    owner = hashlib.sha256(b"email:ivan@example.com").hexdigest()
    assert has(str(world["owner"]), owner, "согласия: pd 1 от 20")
    assert has(nameless_id, "адреса не было; согласия: нет")
    assert has("- контакт клиента (почта): " + hashlib.sha256(b"email:buh@example.com").hexdigest())
    assert has("сайты клиента: удалено, записей 1") and has("журнал выгрузок брифа", "обезличено, записей 2")
    assert has("оплаты клиента: запись сохранена, свободный текст стерт, записей 1")
    kept = lines[lines.index("Что сохраняется и почему:"):]
    assert any("оплаты: сумма" in x and "5 лет" in x for x in kept)
    assert not any("операции из выписки" in x for x in kept)  # операций клиента не было


def test_paper_act_without_contact_does_not_invent_it(db, world):
    run_apply(db, world)
    [path] = [f for f in world["acts"].iterdir() if f.name.endswith(".txt.age")]
    assert "контакт клиента" not in decrypt(world, path).decode()


def test_person_is_found_by_the_hash_of_any_login_name(db, world):
    """Логин с «_» и почта Яндекса дают тот же ключ, что вход (access.keys_for), иначе человека в акте не найти."""
    owner = db.get(AppUser, world["owner"])
    owner.yandex_uid = "77"
    owner.yandex_login, owner.yandex_email = "Ivan_Petrov", "ivan.p+shop@ya.ru"
    db.commit()
    run_apply(db, world)
    [path] = [f for f in world["acts"].iterdir() if f.name.endswith(".json.age")]
    [person] = json.loads(decrypt(world, path))["subject"]["people"]
    assert person["identity_sha256"] == sorted(hashlib.sha256(k).hexdigest() for k in (
        b"email:ivan@example.com", b"ya:ivan_petrov", b"ya:ivan-p"))


def test_database_error_is_printed_without_values(db, world, monkeypatch, capsys):
    """Текст ошибки базы содержит параметры запроса: в вывод (журнал Actions) идет только ее вид."""
    from sqlalchemy.exc import OperationalError

    def broken(*a, **kw):
        raise OperationalError("SELECT 1", {"email": "ivan@example.com"}, Exception("ivan@example.com"))

    monkeypatch.setattr(cd, "dry_run", broken)
    assert cd.main(["dry-run", world["ref"]]) == 3
    out = capsys.readouterr()
    assert "OperationalError" in out.err and "ivan" not in out.out + out.err


def test_contact_without_email_is_named_in_the_act(db, world):
    db.get(Client, world["a"]).contact_phone = "+79990001122"
    db.commit()
    run_apply(db, world)
    [path] = [f for f in world["acts"].iterdir() if f.name.endswith(".txt.age")]
    shown = decrypt(world, path).decode("utf-8")
    assert "контакт клиента (телефон): почты не было" in shown and "9990001122" not in shown


def lost(*a, **kw):
    from sqlalchemy.exc import OperationalError
    raise OperationalError("SELECT 1", {"email": "ivan@example.com"}, Exception("server closed the connection"))


def ready(db, world):
    """Окно заявки открыто по настоящим часам: команда берет время сама."""
    now = datetime.now(UTC)
    req = db.get(DeletionRequest, world["req"])
    req.created_at, req.decided_at = now - timedelta(days=10), now - timedelta(days=8)
    db.commit()
    cd.revoke(db, world["ref"], gw=gw())
    cd.dry_run(db, world["ref"])
    return ["apply", world["ref"], "--request", str(world["req"]), "--backup-at", now.isoformat()]


def test_connection_lost_after_commit_is_not_reported_as_no_change(db, world, monkeypatch, capsys):
    """Связь пропала уже после фиксации: данных нет, и команда не говорит, что изменения не сохранены."""
    args = ready(db, world)
    monkeypatch.setattr(cd, "residual", lost)
    assert cd.main(args) == 3
    err = capsys.readouterr().err
    assert "исход неизвестен: проверьте командой verify" in err and "не сохранены" not in err and "ivan" not in err
    db.expire_all()
    assert db.get(Client, world["a"]).status == "deleted"
    assert len([f for f in world["acts"].iterdir() if f.suffix == ".age"]) == 2


@pytest.mark.parametrize("saved", [True, False])
def test_act_survives_connection_lost_on_commit(db, world, monkeypatch, capsys, saved):
    """Ответ на фиксацию не пришел: база могла ее принять, поэтому единственный акт не стирается."""
    from sqlalchemy.orm import Session

    args, real = ready(db, world), Session.commit

    def commit(self):
        if saved:
            real(self)
        lost()

    db.commit()
    monkeypatch.setattr(Session, "commit", commit)
    assert cd.main(args) == 3
    assert "исход неизвестен" in capsys.readouterr().err
    db.expire_all()
    assert (db.get(Client, world["a"]).status == "deleted") is saved
    files = sorted(world["acts"].iterdir())
    assert len(files) == 2 and all(f.name.startswith(".tmp-") for f in files)
    assert any(json.loads(decrypt(world, f))["client_ref"] == world["ref"] for f in files
               if decrypt(world, f).startswith(b"{"))
    # verify дает имя акту только исполненного удаления; файл прошлой неудачной попытки не трогает
    monkeypatch.undo()
    monkeypatch.setenv(cd.ACTS_DIR_ENV, str(world["acts"]))
    old = world["acts"] / (".tmp-act-%s-20200101T000000.json.age.x" % world["req"])
    old.write_bytes(b"old")
    result = cd.verify(db, world["ref"])
    assert (result["ok"], result["act"]) == (saved, saved) and old.read_bytes() == b"old"
    named = [f for f in world["acts"].iterdir() if f.name.startswith("act-")]
    assert len(named) == (2 if saved else 0)
    if saved:
        [data] = [f for f in named if f.name.endswith(".json.age")]
        assert json.loads(decrypt(world, data))["request_id"] == str(world["req"])
        for f in named:
            f.unlink()
        assert cd.verify(db, world["ref"])["act"] is False  # актов нет: проверка это говорит


def test_connection_lost_in_the_middle_of_revoke(db, world, monkeypatch, capsys):
    """Отзыв сохраняется по видам доступа: ошибка на последнем не отменяет прежние."""
    from echo_api import deletion_revoke as dr
    real = dr.revoke_all
    monkeypatch.setattr(cd, "revoke_all", lambda d, r, g, at=None: real(d, r, gw(), at=at))
    monkeypatch.setattr(dr, "_threads", lost)
    db.commit()
    assert cd.main(["revoke", world["ref"], "--request", str(world["req"])]) == 3
    err = capsys.readouterr().err
    assert "часть доступов могла быть отозвана: повторите revoke" in err and "ivan" not in err
    db.expire_all()
    req = db.get(DeletionRequest, world["req"])
    assert set(req.revoke_state) >= {"yandex", "telegram"} and req.revoked_at is None


@pytest.mark.parametrize("whose", ["a", "b"])
def test_team_project_setting_goes_only_with_its_client(db, world, whose):
    """Общий проект команды хранится номером без внешнего ключа (решение 1240)."""
    db.add(PlatformSetting(key="team_project_id", value=str(world[whose])))
    db.commit()
    run_apply(db, world)
    assert n(db, PlatformSetting, key="team_project_id") == (1 if whose == "b" else 0)


def test_kept_payments_lose_free_text(db, world):
    """Для налогового учета остаются сумма и даты; что сотрудник написал о клиенте словами, стирается (В2)."""
    void = dict(amount_minor=100, paid_on=date(2026, 12, 2), period_from=date(2026, 12, 1),
                period_to=date(2026, 12, 31), voided_at=AT, void_reason="Иван ошибся", note="звонил Иван")
    db.add_all([ClientPayment(client_id=world[k], **void) for k in ("a", "b")])
    db.commit()
    run_apply(db, world)
    db.expire_all()
    rows = {k: db.execute(select(ClientPayment.note, ClientPayment.void_reason, ClientPayment.amount_minor)
                          .where(ClientPayment.client_id == world[k]).order_by(ClientPayment.amount_minor)).all()
            for k in ("a", "b")}
    assert rows["a"] == [("", "стерто при удалении данных клиента", 100), ("", None, 150000)]
    assert rows["b"] == [("звонил Иван", "Иван ошибся", 100), ("оплата", None, 150000)]


def test_apply_twice_is_refused(db, world):
    run_apply(db, world)
    with pytest.raises(cd.DeleteError) as e:
        run_apply(db, world)
    assert e.value.code == "not_approved"


@pytest.mark.parametrize("approved_days_ago, submitted_days_ago, overdue, code", [
    (3, 10, False, "window_not_open"),  # 7 дней после одобрения еще не прошли
    (8, 27, False, "overdue_flag_required"),  # после 25-го дня только с --overdue
])
def test_window_refusals(db, world, approved_days_ago, submitted_days_ago, overdue, code):
    req = db.get(DeletionRequest, world["req"])
    req.created_at, req.decided_at = AT - timedelta(days=submitted_days_ago), AT - timedelta(days=approved_days_ago)
    db.commit()
    with pytest.raises(cd.DeleteError) as e:
        run_apply(db, world, overdue=overdue)
    assert e.value.code == code
    db.expire_all()
    assert n(db, Site, client_id=world["a"]) == 1


def test_window_never_empty_and_overdue_is_recorded(db, world):
    req = db.get(DeletionRequest, world["req"])
    # одобрена на 24-й день: 7 дней вышли бы за 25-й, исполнение разрешено сразу
    req.created_at, req.decided_at = AT - timedelta(days=24, hours=1), AT - timedelta(hours=1)
    db.commit()
    assert cd.window(req)[0] == req.decided_at
    assert run_apply(db, world)["timing"]["after_25th_day"] is False


def test_overdue_with_flag(db, world):
    req = db.get(DeletionRequest, world["req"])
    req.created_at, req.decided_at = AT - timedelta(days=32), AT - timedelta(days=20)
    db.commit()
    timing = run_apply(db, world, overdue=True)["timing"]
    assert timing["after_25th_day"] is True and timing["days_over_30"] == 2


def test_plan_backup_and_recipient_are_required(db, world, monkeypatch):
    with pytest.raises(cd.DeleteError) as e:  # одобрено при выключенном флаге: сначала отзыв
        cd.apply(db, world["ref"], backup_at=AT, at=AT)
    assert e.value.code == "revoke_required"
    cd.revoke(db, world["ref"], gw=gw(), at=AT)
    with pytest.raises(cd.DeleteError) as e:  # нет сухого прогона
        cd.apply(db, world["ref"], backup_at=AT, at=AT)
    assert e.value.code == "no_plan"
    cd.dry_run(db, world["ref"], at=AT - timedelta(hours=2))
    with pytest.raises(cd.DeleteError) as e:
        cd.apply(db, world["ref"], backup_at=AT, at=AT)
    assert e.value.code == "plan_stale"
    with pytest.raises(cd.DeleteError) as e:
        cd.apply(db, world["ref"], backup_at=AT - timedelta(hours=2), at=AT)
    assert e.value.code == "backup_stale"
    monkeypatch.setenv(cd.RECIPIENT_ENV, "not-a-key")
    with pytest.raises(cd.DeleteError) as e:
        run_apply(db, world)
    assert e.value.code == "no_recipient"
    db.expire_all()
    assert n(db, Site, client_id=world["a"]) == 1


def test_rows_added_after_dry_run_refuse_apply(db, world):
    cd.revoke(db, world["ref"], gw=gw(), at=AT)
    cd.dry_run(db, world["ref"], at=AT - timedelta(minutes=5))
    db.add(AuditLog(client_id=world["a"], actor_role="system", action="late.write"))
    db.commit()
    with pytest.raises(cd.DeleteError) as e:
        cd.apply(db, world["ref"], backup_at=AT, at=AT)
    assert e.value.code == "plan_mismatch"
    db.expire_all()
    assert n(db, AuditLog, client_id=world["a"], action="late.write") == 1 and db.get(Client, world["a"]).status is None


def test_encryption_failure_rolls_back_everything(db, world, monkeypatch):
    monkeypatch.setenv(cd.AGE_BIN_ENV, "/bin/false")
    with pytest.raises(subprocess.CalledProcessError):
        run_apply(db, world)
    db.expire_all()
    assert n(db, Site, client_id=world["a"]) == 1 and db.get(AppUser, world["owner"]) is not None
    assert db.get(DeletionRequest, world["req"]).status == "approved"
    assert list(world["acts"].iterdir()) == []  # ни акта, ни временных файлов


def test_cli_prints_no_values(db, world, capsys):
    assert cd.main(["dry-run", world["ref"]]) == 0
    out = capsys.readouterr().out
    assert out.startswith("dry-run: ") and "ivan" not in out and "example" not in out
    late = ["apply", world["ref"], "--request", str(world["req"]), "--backup-at"]
    assert cd.main([*late, "2026-12-20T10:00:00"]) == 2  # время без пояса
    assert "bad_backup_at" in capsys.readouterr().err


def test_apply_needs_the_request_number_of_this_client(db, world, capsys):
    """Оператор вставляет номер заявки из dry-run: id чужого клиента с ним не сойдется, и ничего не удалится."""
    cd.revoke(db, world["ref"], gw=gw())
    cd.dry_run(db, world["ref"])
    at = datetime.now(UTC).isoformat()
    assert cd.main(["apply", world["ref"], "--request", str(uuid.uuid4()), "--backup-at", at]) == 2
    assert "отказ wrong_request" in capsys.readouterr().err
    db.expire_all()
    assert db.get(Client, world["a"]).status != "deleted" and n(db, Site, client_id=world["a"]) == 1
    for args in (["apply", world["ref"], "--backup-at", at], ["revoke", world["ref"]]):
        with pytest.raises(SystemExit):
            cd.main(args)


def test_revoke_needs_the_request_number_of_this_client(db, world, monkeypatch, capsys):
    monkeypatch.setattr(cd, "revoke_all", lost)  # до отзыва дойти не должно
    db.commit()
    assert cd.main(["revoke", world["ref"], "--request", str(uuid.uuid4())]) == 2
    assert "отказ wrong_request" in capsys.readouterr().err


def test_list_shows_only_approved_requests(db, world, capsys):
    """id клиента и номер заявки оператору больше взять негде; имен и адресов в строке нет."""
    db.add(DeletionRequest(client_id=world["b"], client_ref=str(world["b"]), status="new", created_at=AT))
    db.commit()
    assert cd.main(["list"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[-1] == "итог: list approved=1 r=%s:%s:2026-12-19:2027-01-04" % (world["ref"], world["req"])
    assert "petrov" not in out and '"revoked": false' in out
    other = db.scalars(select(DeletionRequest).where(DeletionRequest.client_id == world["b"])).one()
    other.status, other.decided_at = "approved", AT
    for days, order in ((3, [world["ref"], str(world["b"])]), (20, [str(world["b"]), world["ref"]])):
        other.created_at = AT - timedelta(days=days)  # первой идет поданная раньше (у первой 10 дней), а не меньший id
        db.commit()
        assert [r["client_ref"] for r in cd.waiting(db)["requests"]] == order
    many = {"requests": [{"client_ref": world["ref"], "request_id": str(world["req"]), "from": cd._iso(AT),
                          "to": cd._iso(AT)}] * 12}
    line = cd.brief("list", many)
    assert line.startswith("итог: list approved=12 ") and line.count(" r=") == 10


def test_revoke_is_off_without_flag(db, world, monkeypatch, capsys):
    """Отзыв необратим: без флага исполнения он не начинается, как и удаление."""
    monkeypatch.delenv(cd.FLAG_ENV)
    monkeypatch.setattr(cd, "revoke_all", lost)  # до отзыва дойти не должно
    db.commit()
    assert cd.main(["revoke", world["ref"], "--request", str(world["req"])]) == 2
    assert "отказ disabled" in capsys.readouterr().err


def test_verify_says_what_is_missing(db, world, capsys):
    """По строке итога оператор решает, удалено ли: ни один признак не «yes» просто так, код 0 только при всех."""
    db.commit()
    assert cd.main(["verify", world["ref"]]) == 1
    assert "итог: verify ok=no stub=no act=no" in capsys.readouterr().out
    assert cd.main(["dry-run", world["ref"]]) == 0
    assert " revoked=no live_access=connection,telegram " in capsys.readouterr().out
    assert cd.main(ready(db, world)) == 0
    assert " act_files=2 residual=0" in capsys.readouterr().out
    assert cd.main(["verify", world["ref"]]) == 0
    assert "итог: verify ok=yes stub=yes act=yes residual=0" in capsys.readouterr().out
    next(world["acts"].glob("act-*.txt.age")).unlink()  # из двух файлов акта остался один
    assert cd.main(["verify", world["ref"]]) == 1
    assert "итог: verify ok=no stub=yes act=no residual=0" in capsys.readouterr().out


def test_late_row_makes_the_run_red(db, world, monkeypatch, capsys):
    """Процесс, который ждал блокировку, дописал строку клиента после удаления: запуск не зеленый."""
    args = ready(db, world)
    monkeypatch.setattr(cd, "residual", lambda *a: {"site": 1})
    assert cd.main(args) == 1
    assert " residual=1" in capsys.readouterr().out


def test_unconfirmed_telegram_exit_is_shown():
    line = cd.brief("revoke", {"google": "not_confirmed", "telegram": {"left": 1, "failed": 2, "private": 0}})
    assert line == "итог: revoke google=not_confirmed telegram=left:1,failed:2,private:0"


def test_finish_act_never_overwrites_or_guesses(db, world):
    req = db.get(DeletionRequest, world["req"])
    req.executed_at = AT
    world["acts"].mkdir()
    done, txt = cd._act_files(req.id, cd._iso(AT), world["acts"])
    done.write_bytes(b"done")
    for name in (done.name, txt.name, txt.name):
        (world["acts"] / (".tmp-%s.%s" % (name, uuid.uuid4().hex))).write_bytes(b"other")
    assert cd.finish_act(req, world["acts"]) is False  # два кандидата на один файл: решает человек
    assert done.read_bytes() == b"done" and not txt.exists()


# ------------------------------------------------------------------ отзыв доступов при одобрении


@pytest.fixture
def boss(web, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    return web


def _new_request(db):
    c = Client(name="Клиент", slug="klient")
    db.add(c)
    db.flush()
    db.add(Connection(client_id=c.id, provider="google", provider_uid="g", status="active",
                      refresh_token_enc=crypto.encrypt("g-refresh", c.id, "google", "refresh")))
    db.add(NotifyChat(client_id=c.id, tg_chat_id=-300, chat_type="supergroup"))
    db.add(NotifyChat(client_id=c.id, tg_chat_id=77, chat_type="private"))
    req = DeletionRequest(client_id=c.id, client_ref=str(c.id), status="new")
    db.add(req)
    db.commit()
    return c.id, req.id


class FakeGoogle:
    def __init__(self):
        self.revoked = []

    def revoke(self, token):
        self.revoked.append(token)
        return True


def test_approve_without_flag_is_only_a_mark(boss, db, monkeypatch):
    monkeypatch.delenv(cd.FLAG_ENV, raising=False)
    cid, rid = _new_request(db)
    r = boss.post("/api/admin/deletion-requests/%s/approve" % rid, json={}, headers=H)
    assert r.status_code == 200 and r.json()["revoke_state"] is None and r.json()["revoked_at"] is None
    db.expire_all()
    conn = db.scalar(select(Connection).where(Connection.client_id == cid))
    assert conn.status == "active" and conn.refresh_token_enc is not None


def test_approve_with_flag_revokes_external_access(boss, db, monkeypatch):
    monkeypatch.setenv(cd.FLAG_ENV, "1")
    google, tg = FakeGoogle(), FakeTelegram()
    app.dependency_overrides[dr.get_revoke_gateways] = lambda: Gateways(google=google, telegram=tg)
    try:
        cid, rid = _new_request(db)
        r = boss.post("/api/admin/deletion-requests/%s/approve" % rid, json={}, headers=H)
    finally:
        app.dependency_overrides.pop(dr.get_revoke_gateways, None)
    assert r.status_code == 200, r.text
    state = r.json()["revoke_state"]
    assert state == {"google": "revoked", "yandex": "none", "wordpress": "none", "repo": "none",
                     "telegram": {"left": 1, "failed": 0, "private": 1}, "tg_channel": "none", "vk": "none",
                     "threads": "none"}
    assert google.revoked == ["g-refresh"] and tg.left == [("leaveChat", -300)]
    db.expire_all()
    conn = db.scalar(select(Connection).where(Connection.client_id == cid))
    assert conn.status == "revoked" and conn.refresh_token_enc is None
    assert {c.status for c in db.scalars(select(NotifyChat).where(NotifyChat.client_id == cid))} == {"unlinked"}
    assert "g-refresh" not in r.text and "-300" not in stable_text(r.text)


def test_revoke_failure_keeps_approval(boss, db, monkeypatch):
    monkeypatch.setenv(cd.FLAG_ENV, "1")

    def broken(*a, **kw):
        raise RuntimeError("сбой")

    monkeypatch.setattr(dr, "revoke_all", broken)
    cid, rid = _new_request(db)
    r = boss.post("/api/admin/deletion-requests/%s/approve" % rid, json={}, headers=H)
    assert r.status_code == 200 and r.json()["status"] == "approved" and r.json()["revoke_state"] is None


# ------------------------------------------------------------------ заглушка на экране денег


def test_stub_status_cannot_be_changed_by_finance(boss, db):
    c = Client(name="Клиент удален", slug="deleted-00000000", status="deleted")
    db.add(c)
    db.commit()
    r = boss.post("/api/admin/finance/clients/%s/status" % c.id, json={"status": "active"}, headers=H)
    assert r.status_code == 409 and r.json() == {"error": "client_deleted"}
    r = boss.post("/api/admin/finance/clients/%s/payments" % c.id, headers=H, json={
        "amount_minor": 100, "currency": "RUB", "paid_on": "2026-12-01", "period_from": "2026-12-01",
        "period_to": "2026-12-31", "note": ""})
    assert r.status_code == 409 and r.json() == {"error": "client_deleted"}
    db.expire_all()
    assert db.get(Client, c.id).status == "deleted"



# ------------------------------------------------------------------ отзыв: повтор и сбой (приемка PR 680, С1, С2)


def _google(db, cid, uid, token):
    db.add(Connection(client_id=cid, provider="google", provider_uid=uid, status="active",
                      refresh_token_enc=crypto.encrypt(token, cid, "google", "refresh")))
    db.commit()


def test_access_connected_after_revoke_blocks_apply_until_revoked_again(db, world):
    cd.revoke(db, world["ref"], gw=gw(), at=AT - timedelta(hours=2))
    _google(db, world["a"], "g2", "g-new-refresh")  # клиент подключил Google снова за окно
    cd.dry_run(db, world["ref"], at=AT - timedelta(minutes=5))
    with pytest.raises(cd.DeleteError) as e:
        cd.apply(db, world["ref"], backup_at=AT - timedelta(minutes=10), at=AT)
    assert e.value.code == "revoke_required" and "connection" in str(e.value)
    google = FakeGoogle()
    state = cd.revoke(db, world["ref"], gw=Gateways(google=google, telegram=FakeTelegram()), at=AT - timedelta(hours=1))
    assert google.revoked == ["g-new-refresh"] and state["google"] == "revoked"
    assert state["yandex"] == "erased_client_must_revoke"  # первый итог не затерт словом none
    with pytest.raises(cd.DeleteError) as e:  # отзыв изменил журнал клиента: старый план не годится
        cd.apply(db, world["ref"], backup_at=AT - timedelta(minutes=10), at=AT)
    assert e.value.code == "plan_mismatch"
    cd.dry_run(db, world["ref"], at=AT - timedelta(minutes=4))
    out = cd.apply(db, world["ref"], backup_at=AT - timedelta(minutes=10), at=AT)
    act = json.loads(decrypt(world, next(f for f in world["acts"].iterdir() if f.name.endswith(".json.age"))))
    assert out["residual"] == {} and act["revoke"]["google"] == "revoked"


def _save(db, cid, uid, name, **kw):
    """Google подключают так же, как в кабинете: настоящей записью токенов."""
    tokens = SimpleNamespace(access_token="a-" + name, refresh_token="r-" + name, expires_at=AT.timestamp() + 9e8,
                             scope=None)
    connections.save_tokens(db, cid, uid, "", tokens, provider="google", **kw)


def _sites(db, world, a, b):
    for cid, url in ((world["a"], a), (world["b"], b)):
        if url is None:
            db.execute(delete(Site).where(Site.client_id == cid))
        else:
            db.execute(update(Site).where(Site.client_id == cid).values(url=url))
    db.commit()


GRANTS = {  # что сделали до отзыва (w: проекты, d: Дарина, p: прежний сотрудник) и итог Google у удаляемого
    "один человек": (lambda db, w, d, p: (_save(db, w["a"], d, "A"), _save(db, w["b"], d, "B")), "shared"),
    "сосед: отключил один, подключил другой": (lambda db, w, d, p: (
        _save(db, w["a"], d, "A"), _save(db, w["b"], p, "B0"), connections.revoke(db, w["b"], provider="google"),
        _save(db, w["b"], d, "B")), "shared"),
    "сосед: другой подключил поверх": (lambda db, w, d, p: (
        _save(db, w["a"], d, "A"), _save(db, w["b"], p, "B0"), _save(db, w["b"], d, "B")), "shared"),
    "удаляемый: другой подключил поверх": (lambda db, w, d, p: (
        _save(db, w["a"], p, "A0"), _save(db, w["a"], d, "A"), _save(db, w["b"], d, "B")), "shared"),
    "старые строки, владелец один": (lambda db, w, d, p: (
        _save(db, w["a"], d, "A"), _save(db, w["b"], p, "B"), db.execute(update(Membership).where(
            Membership.client_id == w["b"], Membership.role == "owner").values(user_id=w["owner"])),
        db.commit()), "shared"),
    "участник общий, владельцы разные": (lambda db, w, d, p: (
        _save(db, w["a"], d, "A"), _save(db, w["b"], p, "B")), "revoked"),
    "у соседа нет сайта, человек один": (lambda db, w, d, p: (
        _save(db, w["a"], d, "A"), _save(db, w["b"], d, "B"), _sites(db, w, "https://ivan.ru", None)), "shared"),
    "тот же сайт": (lambda db, w, d, p: (
        _save(db, w["a"], d, "A"), _save(db, w["b"], p, "B"),
        _sites(db, w, "https://ivan.ru", "http://www.ivan.ru")), "shared"),
    "у соседа поддомен": (lambda db, w, d, p: (
        _save(db, w["a"], d, "A"), _save(db, w["b"], p, "B"),
        _sites(db, w, "https://ivan.ru", "https://blog.ivan.ru")), "shared"),
    "удаляемый на поддомене": (lambda db, w, d, p: (
        _save(db, w["a"], d, "A"), _save(db, w["b"], p, "B"),
        _sites(db, w, "https://m.ivan.ru", "https://ivan.ru")), "shared"),
    "похожее имя сайта": (lambda db, w, d, p: (
        _save(db, w["a"], d, "A"), _save(db, w["b"], p, "B"),
        _sites(db, w, "https://ivan.ru", "https://notivan.ru")), "revoked"),
    "сайтов нет у обоих": (lambda db, w, d, p: (
        _save(db, w["a"], d, "A"), _save(db, w["b"], p, "B"), _sites(db, w, None, None)), "revoked"),
    "у удаляемого нет сайта": (lambda db, w, d, p: (
        _save(db, w["a"], d, "A"), _save(db, w["b"], p, "B"), _sites(db, w, None, "https://ivan.ru")), "revoked"),
    "авторы неизвестны": (lambda db, w, d, p: (_save(db, w["a"], None, "A"), _save(db, w["b"], None, "B")), "revoked"),
    "сосед уже отключил": (lambda db, w, d, p: (
        _save(db, w["a"], d, "A"), _save(db, w["b"], d, "B"), connections.revoke(db, w["b"], provider="google")),
        "revoked"),
    "у соседа только Яндекс": (lambda db, w, d, p: (
        _save(db, w["a"], d, "A"), db.execute(update(Connection).where(
            Connection.client_id == w["b"], Connection.provider == "yandex").values(created_by=d)),
        db.commit()), "revoked"),
    "удаляемый по ссылке": (lambda db, w, d, p: (
        _save(db, w["a"], d, "A", delegated_domain="ivan.ru"), _save(db, w["b"], d, "B")), "erased_client_must_revoke"),
    "у удаляемого Google не было": (lambda db, w, d, p: (
        _save(db, w["b"], d, "B"), _sites(db, w, "https://ivan.ru", "https://ivan.ru")), "none"),
}


@pytest.mark.parametrize("name", GRANTS)
def test_google_grant_needed_by_another_client_stays(db, world, name):
    """Отзыв у Google снимает разрешение всего аккаунта: дубль проекта не должен отключить Google рабочему."""
    daria, former = (AppUser(email="%s@example.com" % n, display_name=n) for n in ("d", "p"))
    db.add_all([daria, former])
    if db.scalar(select(Connection.id).where(Connection.client_id == world["b"])) is None:
        db.add(Connection(client_id=world["b"], provider="yandex", provider_uid="y", status="active"))
    db.commit()
    make, state = GRANTS[name]
    make(db, world, daria.id, former.id)
    kept = db.scalar(select(Connection.refresh_token_enc).where(Connection.client_id == world["b"],
                                                                Connection.provider == "google"))
    google = FakeGoogle()
    gates = Gateways(google=google, telegram=FakeTelegram())
    assert cd.revoke(db, world["ref"], gw=gates, at=AT - timedelta(hours=1))["google"] == state
    assert google.revoked == (["r-A"] if state == "revoked" else [])
    db.expire_all()
    mine, near = (connections.get(db, world[k], provider="google") for k in "ab")
    assert mine is None or (mine.status, mine.refresh_token_enc) == ("revoked", None)  # у нас стерто всегда
    assert near is None or near.refresh_token_enc == kept  # сосед не задет


def test_vk_key_is_erased_and_recorded(db, world):
    """Ключ сообщества подключили после отзыва: исполнение ждет, повторный отзыв стирает ключ и пишет итог."""
    cd.revoke(db, world["ref"], gw=gw(), at=AT - timedelta(hours=2))
    db.add(VkChannelAccess(client_id=world["a"], status="active", group_id=77, token_enc=b"x"))
    db.commit()
    cd.dry_run(db, world["ref"], at=AT - timedelta(minutes=5))
    with pytest.raises(cd.DeleteError) as e:
        cd.apply(db, world["ref"], backup_at=AT - timedelta(minutes=10), at=AT)
    assert e.value.code == "revoke_required"
    assert cd.revoke(db, world["ref"], gw=gw(), at=AT - timedelta(hours=1))["vk"] == "erased_client_must_revoke"
    db.expire_all()
    row = db.scalar(select(VkChannelAccess).where(VkChannelAccess.client_id == world["a"]))
    assert (row.status, row.token_enc, row.group_id) == ("revoked", None, None)


def test_partial_revoke_failure_keeps_done_kinds(db, world, monkeypatch):
    from echo_api import deletion_revoke as rv

    _google(db, world["a"], "g1", "g-refresh")
    google = FakeGoogle()

    def boom(*a, **kw):
        raise crypto.KeyUnavailable("нет ключа")

    real = rv._wordpress
    monkeypatch.setattr(rv, "_wordpress", boom)
    with pytest.raises(crypto.KeyUnavailable):
        cd.revoke(db, world["ref"], gw=Gateways(google=google, telegram=FakeTelegram()), at=AT - timedelta(hours=2))
    db.expire_all()
    req = db.get(DeletionRequest, world["req"])
    assert google.revoked == ["g-refresh"]
    assert req.revoke_state == {"google": "revoked", "yandex": "erased_client_must_revoke"}
    assert req.revoked_at is None  # отзыв не закончен: исполнение откажет
    cd.dry_run(db, world["ref"], at=AT - timedelta(minutes=5))
    with pytest.raises(cd.DeleteError) as e:
        cd.apply(db, world["ref"], backup_at=AT - timedelta(minutes=10), at=AT)
    assert e.value.code == "revoke_required"
    monkeypatch.setattr(rv, "_wordpress", real)
    state = cd.revoke(db, world["ref"], gw=gw(), at=AT - timedelta(hours=1))
    assert state["google"] == "revoked" and state["yandex"] == "erased_client_must_revoke"
    assert state["telegram"] == {"failed": 0, "left": 1, "private": 0}


def test_access_connected_while_apply_waits_lock_is_caught(db, world, monkeypatch):
    """Ж1 приемки: доступ, подключенный между первой проверкой и блокировкой строки клиента, ловит повтор под
    блокировкой (вставка строки доступа ждет FOR UPDATE клиента, поэтому вторая проверка ее видит)."""
    cd.revoke(db, world["ref"], gw=gw(), at=AT - timedelta(hours=2))
    cd.dry_run(db, world["ref"], at=AT - timedelta(minutes=5))
    real = cd.live_access
    calls = []

    def late(db_, cid):
        calls.append(cid)
        return real(db_, cid) if len(calls) == 1 else ["connection"]  # первая проверка чиста, под блокировкой нет

    monkeypatch.setattr(cd, "live_access", late)
    with pytest.raises(cd.DeleteError) as e:
        cd.apply(db, world["ref"], backup_at=AT - timedelta(minutes=10), at=AT)
    assert e.value.code == "revoke_required" and len(calls) == 2
    db.expire_all()
    assert db.get(DeletionRequest, world["req"]).status == "approved" and not world["acts"].exists()


def test_downgrade_refuses_after_partial_revoke(db, world):
    """Ж2 приемки: откат 0064 не стирает частичный итог отзыва (revoke_state без revoked_at)."""
    import importlib.util

    db.get(DeletionRequest, world["req"]).revoke_state = {"google": "revoked"}
    db.commit()
    path = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0064_client_delete.py"
    spec = importlib.util.spec_from_file_location("mig_0064_client_delete", path)
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)

    class Op:
        def get_bind(self):
            return db.connection()

    old = mig.op
    mig.op = Op()
    try:
        with pytest.raises(RuntimeError, match="хотя бы частично"):
            mig.downgrade()
    finally:
        mig.op = old
        db.rollback()


@pytest.mark.parametrize("left", [False, True])
def test_apply_locks_people_before_the_client(db, world, left):
    """#1433: кабинет берет человека, потом клиента. Удаление в обратном порядке ждало бы его, а он удаление."""
    if left:  # вход ему уже закрыли, помнит только журнал
        db.execute(text("DELETE FROM membership WHERE user_id = :u"), {"u": world["owner"]})
        db.add(AuditLog(client_id=world["a"], actor_user_id=world["owner"], actor_role="client",
                        action="client.joined"))
        db.commit()
    cd.revoke(db, world["ref"], gw=gw(), at=AT - timedelta(minutes=6))
    cd.dry_run(db, world["ref"], at=AT - timedelta(minutes=5))
    bind = db.get_bind()
    db.rollback()

    def run():
        with Session(bind=bind) as s:
            cd.apply(s, world["ref"], backup_at=AT - timedelta(minutes=10), at=AT)

    with ThreadPoolExecutor(1) as pool, Session(bind=bind) as cabinet:
        cabinet.execute(text("SELECT id FROM app_user WHERE id = :u FOR NO KEY UPDATE"), {"u": world["owner"]})
        job, until = pool.submit(run), time.monotonic() + 10
        while not blocked(bind):
            assert time.monotonic() < until and not job.done()
            time.sleep(0.02)
        cabinet.execute(text("SELECT id FROM client WHERE id = :c FOR NO KEY UPDATE"), {"c": world["a"]})
        cabinet.commit()
        job.result(timeout=30)
    db.expire_all()
    assert db.get(Client, world["a"]).status == "deleted"
