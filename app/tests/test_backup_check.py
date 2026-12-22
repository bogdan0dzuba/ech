"""Расшифровка токенов в восстановленной базе (Issue #18, echo_api.backup_check): только чтение, без значений."""
import uuid

import pytest
from notify_support import make_client
from sqlalchemy import select, text

from echo_api import backup_check, connections, crypto, mfa
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.models import AuditReport, Connection, UserTotp, now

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


def test_login_password_is_checked(db, monkeypatch, capsys):
    """Пароль входа (решение 900): строка argon2id зашифрована тем же ключом, копия без ключа его теряет."""
    from echo_api import passwords
    from echo_api.models import AppUser, UserPassword

    user = AppUser(email="person@example.test", display_name="person")
    db.add(user)
    db.flush()
    db.add(UserPassword(user_id=user.id, hash_enc=passwords._seal(user.id, "$argon2id$v=19$m=19456,t=2,p=1$x$y")))
    db.commit()
    code, out = run_main(monkeypatch, capsys)
    assert code == 0 and "password: проверено 1, нечитаемых 0" in out and "argon2id" not in out
    monkeypatch.setenv("TOKEN_ENC_KEY", crypto.generate_key())
    code, out = run_main(monkeypatch, capsys)
    assert code == 1 and "password: проверено 1, нечитаемых 1" in out


@pytest.mark.parametrize("field", ["secret_enc", "pending_enc"])
def test_totp_secret_is_checked(db, field, monkeypatch, capsys):
    """Аудит A3-06: копия, где нечитаемы только секреты второго фактора админов, раньше проходила с кодом 0."""
    _client, user = make_client(db)
    stamp = "confirmed_at" if field == "secret_enc" else "pending_at"
    db.add(UserTotp(user_id=user.id, **{field: mfa._seal(user.id, "JBSWY3DPEHPK3PXP"), stamp: now()}))
    db.commit()
    code, out = run_main(monkeypatch, capsys)
    assert code == 0 and "totp: проверено 1, нечитаемых 0" in out, out
    monkeypatch.setenv("TOKEN_ENC_KEY", crypto.generate_key())
    code, out = run_main(monkeypatch, capsys)
    assert code == 1 and "totp: проверено 1, нечитаемых 1" in out, out
