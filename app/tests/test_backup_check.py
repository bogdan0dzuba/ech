"""Расшифровка токенов в восстановленной базе (Issue #18, echo_api.backup_check): только чтение, без значений."""
import uuid

import pytest
from notify_support import make_client
from sqlalchemy import select, text

from echo_api import backup_check, connections, crypto
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.models import AuditReport, Connection, now

SECRET_ACCESS, SECRET_REFRESH = "y0_access_SECRET_VALUE", "1:refresh_SECRET_VALUE"


@pytest.fixture
def conn(db):
    client, user = make_client(db)
    tokens = y.Tokens(SECRET_ACCESS, SECRET_REFRESH, 4102444800, " ".join(y.SCOPES))
    return connections.save_tokens(db, client.id, user.id, "uid-1", tokens)


def run_main(monkeypatch, capsys):
    monkeypatch.setattr(backup_check, "session_factory", session_factory)
    code = backup_check.main()
    return code, capsys.readouterr().out


def test_readable_tokens_pass(db, conn, monkeypatch, capsys):
    code, out = run_main(monkeypatch, capsys)
    assert code == 0, out
    assert "yandex: проверено 2, нечитаемых 0" in out
    assert SECRET_ACCESS not in out and SECRET_REFRESH not in out  # значения не печатаются


def test_wrong_key_is_unreadable_not_ok(db, conn, monkeypatch, capsys):
    monkeypatch.setenv("TOKEN_ENC_KEY", crypto.generate_key())  # ключ другой сервера: копия без ключа бесполезна
    code, out = run_main(monkeypatch, capsys)
    assert code == 1 and "нечитаемых 2" in out


def test_previous_key_still_reads(db, conn, monkeypatch, capsys):
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", "A" * 43)
    monkeypatch.setenv("TOKEN_ENC_KEY", crypto.generate_key())
    code, out = run_main(monkeypatch, capsys)
    assert code == 0, out  # смена ключа с PREV читается; rewrap делает отдельная команда


def test_no_encrypted_data_is_no_data_not_ok(db, monkeypatch, capsys):
    code, out = run_main(monkeypatch, capsys)
    assert code == 3 and "нет данных" in out


def test_missing_key_is_distinct_error(db, conn, monkeypatch, capsys):
    monkeypatch.delenv("TOKEN_ENC_KEY")
    code, out = run_main(monkeypatch, capsys)
    assert code == 2


def test_read_only_transaction_changes_nothing(db, conn, monkeypatch, capsys):
    before = db.execute(text("SELECT access_token_enc, refresh_token_enc, updated_at FROM connection")).all()
    run_main(monkeypatch, capsys)
    db.rollback()
    after = db.execute(text("SELECT access_token_enc, refresh_token_enc, updated_at FROM connection")).all()
    assert before == after
    with session_factory()() as s:
        backup_check.check(s)
        with pytest.raises(Exception):
            s.execute(text("UPDATE connection SET status = status"))
        s.rollback()
    assert db.scalar(select(Connection.id)) is not None


def test_platform_bot_token_is_checked(db, bot, monkeypatch, capsys):
    code, out = run_main(monkeypatch, capsys)
    assert code == 0, out
    assert "telegram_notify: проверено 1, нечитаемых 0" in out
    monkeypatch.setenv("TOKEN_ENC_KEY", crypto.generate_key())
    code, out = run_main(monkeypatch, capsys)
    assert code == 1 and "telegram_notify: проверено 1, нечитаемых 1" in out


def test_audit_contact_is_checked(db, monkeypatch, capsys):
    rid = uuid.uuid4()
    db.add(AuditReport(id=rid, key_sha256="a" * 64, host="example.test", url="https://example.test/",
                       contact_kind="phone", consent_version="v1", lead_at=now(),
                       contact_enc=crypto.encrypt("+70000000000", rid, "audit", "contact")))
    db.commit()
    code, out = run_main(monkeypatch, capsys)
    assert code == 0 and "audit_contact: проверено 1, нечитаемых 0" in out and "+70000000000" not in out
    monkeypatch.setenv("TOKEN_ENC_KEY", crypto.generate_key())
    code, out = run_main(monkeypatch, capsys)
    assert code == 1 and "audit_contact: проверено 1, нечитаемых 1" in out


def test_bad_key_on_empty_db_is_key_error(db, monkeypatch, capsys):
    monkeypatch.setenv("TOKEN_ENC_KEY", "not a key")
    code, out = run_main(monkeypatch, capsys)
    assert code == 2, out
    monkeypatch.setenv("TOKEN_ENC_KEY", crypto.generate_key())
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", "битый")
    code, out = run_main(monkeypatch, capsys)
    assert code == 2, out


def test_check_failure_is_not_unreadable(monkeypatch, capsys):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    monkeypatch.setenv("TOKEN_ENC_KEY", "A" * 43)
    bad = sessionmaker(create_engine("postgresql+psycopg://nobody:SECRETPW@127.0.0.1:5432/nope"))
    monkeypatch.setattr(backup_check, "session_factory", lambda: bad)
    code = backup_check.main()
    out = capsys.readouterr().out
    assert code == 3 and "проверка не выполнена (OperationalError)" in out
    assert "SECRETPW" not in out and "nobody" not in out


def test_unknown_provider_counts_unreadable(db, conn):
    from echo_api import crypto as c

    db.add(Connection(client_id=conn.client_id, provider="vk", provider_uid="x", status="active",
                      access_token_enc=c.encrypt("t", conn.client_id, "vk", "access")))
    db.commit()
    with session_factory()() as s:
        res = backup_check.check(s)
        s.rollback()
    assert res["yandex"] == (3, 1)  # неизвестный релизу сервис не выдается за прочитанный


# --- connections-check (боевая база, --live): сводка подключений, только чтение, без имен ---

def test_live_summary_counts_and_check_age(db, conn):
    from datetime import timedelta

    lines = backup_check.live_summary(db)
    assert len(lines) == 1 and "подключения yandex: active=1" in lines[0]
    assert "нет данных" in lines[0]  # таймер еще не отработал: возраст проверки не выдумывается
    conn.checked_at = now() - timedelta(hours=2)
    db.commit()
    line = backup_check.live_summary(db)[0]
    assert "последняя 2.0 ч назад" in line and "самая давняя 2.0 ч назад" in line


def test_live_summary_revoked_not_counted_in_age_and_empty_db(db, conn):
    conn.status = "revoked"
    conn.checked_at = now()
    db.commit()
    line = backup_check.live_summary(db)[0]
    assert "revoked=1" in line and "нет данных" in line  # отозванное подключение возраст проверки не продлевает
    db.execute(text("DELETE FROM connection"))
    db.commit()
    assert backup_check.live_summary(db) == ["подключений в базе нет"]


def test_live_main_prints_summary_without_secrets(db, conn, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["backup_check", "--live"])
    code, out = run_main(monkeypatch, capsys)
    assert code == 0, out
    assert "подключения yandex: active=1" in out and "yandex: проверено 2, нечитаемых 0" in out
    assert SECRET_ACCESS not in out and SECRET_REFRESH not in out and str(conn.client_id) not in out


def test_main_without_live_has_no_summary(db, conn, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["backup_check"])
    code, out = run_main(monkeypatch, capsys)
    assert code == 0 and "подключения yandex" not in out


def test_live_summary_counts_never_checked(db, conn):
    from datetime import timedelta

    from notify_support import make_client

    client2, user2 = make_client(db, "Второй", "petr")
    conn.checked_at = now() - timedelta(hours=1)
    other = connections.save_tokens(db, client2.id, user2.id, "uid-2",
                                    y.Tokens("a", "r", 4102444800, " ".join(y.SCOPES)))
    db.commit()
    assert other.checked_at is None
    line = backup_check.live_summary(db)[0]
    assert "active=2" in line and "ни разу не проверено: 1" in line  # MIN пропускает NULL: не проверенное не прячется


def test_live_summary_failure_keeps_decrypt_result(db, conn, monkeypatch, capsys):
    def boom(_db, now=None):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(backup_check, "live_summary", boom)
    monkeypatch.setattr("sys.argv", ["backup_check", "--live"])
    code, out = run_main(monkeypatch, capsys)
    assert code == 0 and "yandex: проверено 2, нечитаемых 0" in out
    assert "сводка подключений: нет данных (RuntimeError)" in out and "secret detail" not in out
