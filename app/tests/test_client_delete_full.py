"""Полный прогон удаления данных клиента на копии базы (Issue #627, docs/DATA-DELETION.md, раздел 5.5).

В каждой таблице лежит строка удаляемого клиента, строка соседа и служебные строки (full_rows.py). С базы снимается
копия (CREATE DATABASE ... TEMPLATE), и на копии те же команды, что у оператора: отзыв, сухой прогон, исполнение,
проверка. Потом вся копия просматривается на след клиента: остаться может только то, что названо в
deletion_rules.REMAINS, а строки соседа и исходная база не меняются."""
import json
import os
import re
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import full_rows as fr
import pytest
from sqlalchemy import create_engine, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from echo_api import client_delete as cd
from echo_api import team_project
from echo_api.database import Base, session_factory
from echo_api.deletion_revoke import Gateways
from echo_api.deletion_rules import (
    DELETE_ORDER,
    DELETION_RULES,
    FINANCE_DELETE,
    NOT_CLIENT_DATA,
    PERSON_ORDER,
    REMAINS,
)

GONE, NEAR, SERVICE = "kanareyka", "sosed", "sluzhba"
WITH_REPORT = {"staff_audit_send"}  # служебная таблица, но строка держится за отчет клиента и уходит вместе с ним
BRIEF = re.compile(r"итог: [a-z-]+( [a-z_]+=[A-Za-z0-9_:.,+-]{1,120}){1,12}")  # как в ops/echo-ctl, client_delete
APP = Path(__file__).resolve().parents[1]


class Telegram:
    def call(self, method, payload):
        from echo_api.telegram_publisher import OK, Reply
        return Reply(OK, result=True)


class Silent:
    def revoke(self, *a):
        return True


def dump(conn) -> dict:
    """Вся база: таблица -> список строк (JSON базы, двоичное в hex)."""
    return {t.fullname: [r for (r,) in conn.execute(text("SELECT to_jsonb(x) FROM %s x ORDER BY to_jsonb(x)::text"
                                                         % t.fullname))] for t in fr.tables()}


def traces(base: dict, words) -> set:
    """Где в базе встречается хоть одно из слов: {(таблица, колонка)}. Двоичные колонки сверяются в hex."""
    needles = [w for word in words for w in (word, word.encode().hex())]
    return {(table, column) for table, rows in base.items() for row in rows for column, value in row.items()
            if any(n in json.dumps(value, ensure_ascii=False) for n in needles)}


def about(base: dict, table: str, words) -> list:
    return [r for r in base[table] if traces({table: [r]}, words)]


@pytest.fixture
def copy(env, tmp_path, monkeypatch):
    if not os.getenv("DATABASE_URL") or os.getenv("ECHO_TESTS_ALLOW_TRUNCATE") != "1":
        pytest.skip("нужны DATABASE_URL тестовой базы и ECHO_TESTS_ALLOW_TRUNCATE=1")
    foreign = {n for n, r in DELETION_RULES.items() if r.action == NOT_CLIENT_DATA} - WITH_REPORT
    everything = {t.fullname for t in fr.tables()}
    at = datetime.now(UTC)
    with session_factory()() as s:
        conn = s.connection()
        service = fr.fill(conn, SERVICE, skip=everything - foreign - {"app_user"})
        gone = fr.fill(conn, GONE, skip=foreign, parents=service)
        near = fr.fill(conn, NEAR, skip=foreign, parents=service)
        log = Base.metadata.tables["platform_audit_log"]
        for mark in (GONE, NEAR):  # записи журнала, которые указывают на клиента не так, как остальные
            cid, slug = str(fr.client_id(mark)), fr.SET["client"]["slug"](mark)
            conn.execute(log.insert(), [
                {"actor_role": "admin", "action": "payment.create", "object_id": "1", "detail": {"client_id": cid}},
                {"actor_role": "system", "action": "weekly_report.rebuild", "object_id": slug,
                 "detail": {"reason": "просил " + mark}}])
        conn.execute(Base.metadata.tables["platform_setting"].insert(),
                     {"key": team_project.SETTING, "value": str(fr.client_id(GONE))})
        req = Base.metadata.tables["deletion_request"]
        conn.execute(update(req).values(created_at=at - timedelta(days=10), decided_at=at - timedelta(days=8)))
        s.commit()
        before = dump(s.connection())
        s.rollback()
        s.get_bind().dispose()
    url = make_url(os.environ["DATABASE_URL"])
    name = "%s_copy" % url.database
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % name))
        # база своя у каждого рабочего процесса pytest: чужое соединение здесь это незакрытый сеанс прежнего теста,
        # а с ним копию снять нельзя
        c.execute(text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :d"),
                  {"d": url.database})
        c.execute(text('CREATE DATABASE "%s" TEMPLATE "%s"' % (name, url.database)))
    key = tmp_path / "owner.key"
    subprocess.run(["age-keygen", "-o", str(key)], check=True, capture_output=True)
    recipient = subprocess.run(["age-keygen", "-y", str(key)], check=True, capture_output=True, text=True).stdout
    monkeypatch.setenv(cd.PLANS_DIR_ENV, str(tmp_path / "plans"))
    monkeypatch.setenv(cd.ACTS_DIR_ENV, str(tmp_path / "acts"))
    monkeypatch.setenv(cd.RECIPIENT_ENV, recipient.strip())
    monkeypatch.setenv(cd.FLAG_ENV, "1")
    target = url.set(database=name)
    engine = create_engine(target)
    try:
        yield {"engine": engine, "url": target.render_as_string(hide_password=False), "before": before, "at": at,
               "gone": gone, "near": near, "key": key, "acts": tmp_path / "acts"}
    finally:
        engine.dispose()
        with admin.connect() as c:
            c.execute(text('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % name))
        admin.dispose()


def cli(copy, *args) -> dict:
    """Команда оператора отдельным процессом на копии."""
    r = subprocess.run([sys.executable, "-m", "echo_api.client_delete", *args], cwd=APP, capture_output=True, text=True,
                       env=os.environ | {"DATABASE_URL": copy["url"]})
    assert r.returncode == 0, "%s: %s" % (args[0], (r.stderr or r.stdout)[-1500:])
    assert GONE not in r.stdout + r.stderr, "в выводе данные клиента"
    full, brief = r.stdout.splitlines()
    assert BRIEF.fullmatch(brief), brief  # иначе echo-ctl не покажет итог: наружу идет только строка этого вида
    return json.loads(full.split(": ", 1)[1])


def test_full_run_on_a_copy_leaves_only_what_is_named(copy):
    ref, person = str(fr.client_id(GONE)), str(copy["gone"]["app_user"]["id"])
    # след клиента: его метка, номер и номера всех его строк, кроме тех, что по описи остаются
    words = {GONE, ref} | {str(r["id"]) for name, r in copy["gone"].items()
                           if name not in REMAINS and isinstance(r.get("id"), uuid.UUID)
                           and r["id"] != copy["near"].get(name, {}).get("id")}
    before = copy["before"]
    for name, rule in DELETION_RULES.items():  # прогон не пустой: у клиента есть строка в каждой его таблице
        assert rule.action == NOT_CLIENT_DATA or about(before, name, words), name

    with Session(copy["engine"]) as s:
        state = cd.revoke(s, ref, gw=Gateways(google=Silent(), wordpress=Silent(), repo=Silent(), telegram=Telegram()))
    assert BRIEF.fullmatch(cd.brief("revoke", state))
    assert BRIEF.pattern[6:] in (APP.parent / "ops/echo-ctl").read_text(encoding="utf-8")
    assert ref in [r["client_ref"] for r in cli(copy, "list")["requests"]]
    plan = cli(copy, "dry-run", ref)
    assert plan["live_access"] == [] and plan["revoked"] is True
    done = cli(copy, "apply", ref, "--request", plan["request_id"], "--backup-at", datetime.now(UTC).isoformat())
    assert done["residual"] == {}
    checked = cli(copy, "verify", ref)
    assert checked["ok"] is True and checked["act"] is True

    with copy["engine"].connect() as c:
        after = dump(c)
    for name in DELETE_ORDER + FINANCE_DELETE + PERSON_ORDER:
        assert not about(after, name, words), "остались строки: " + name
    # след клиента во всей базе в точности равен описи: и лишнего нет, и устаревших строк в описи нет
    assert traces(after, words) == {(t, c) for t, kept in REMAINS.items() for c in kept.columns}
    # слова самого клиента, а не его номер, остаются только в деньгах
    assert {t for t, _ in traces(after, {GONE})} == {"finance.client_payment", "finance.fin_transaction",
                                                     "finance.fin_import"}

    # сосед и служебные строки те же; новые строки журнала и суммы расходов только от самой команды
    for name in before:
        mine = about(before, name, words)
        assert all(r in after[name] for r in before[name] if r not in mine), name
    past = [r for r in after["ai_probe_spend_past"] if r not in before["ai_probe_spend_past"]]
    assert past == [{"day": fr.WHEN.date().isoformat(), "system": "alice", "mode": "live", "kop": 700}]

    raw = opened(copy, ".json.age")
    act = json.loads(raw)
    assert GONE not in raw
    assert [p["user_id"] for p in act["subject"]["people"]] == [person]
    assert act["subject"]["people"][0]["consents"][0]["kind"] == copy["gone"]["consent"]["kind"]
    assert {k["table"] for k in act["kept"]} == set(REMAINS)
    paper = opened(copy, ".txt.age")
    assert GONE not in paper and "Адрес оператора" in paper and all(k.why in paper for k in REMAINS.values())
    with session_factory()() as s:  # команды работали с копией: исходная база не изменилась
        assert dump(s.connection()) == before


def opened(copy, suffix: str) -> str:
    [path] = [p for p in copy["acts"].iterdir() if p.name.endswith(suffix)]
    return subprocess.run(["age", "-d", "-i", str(copy["key"]), str(path)], check=True, capture_output=True,
                          text=True).stdout
