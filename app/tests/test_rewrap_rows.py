"""Перешифровка после смены TOKEN_ENC_KEY: одна функция на все таблицы (crypto.rewrap_rows, Issue #1352).

Каждая строка шифруется прежним ключом с той же привязкой, что в рабочем коде, и после перешифровки обязана читаться
одним новым ключом: ошибка в привязке сделала бы доступ клиента нечитаемым навсегда."""
import uuid

import pytest

from echo_api import (
    ai_keys,
    audit_service,
    connections,
    crypto,
    mfa,
    passwords,
    repo_access,
    threads_access,
    threads_app,
    vk_access,
    wp_credentials,
)
from echo_api.models import (
    AppUser,
    AuditMail,
    AuditReport,
    Client,
    Connection,
    PlatformSecret,
    RepoAccess,
    ThreadsApp,
    ThreadsChannelAccess,
    UserPassword,
    UserTotp,
    VkChannelAccess,
    WpCredential,
    now,
)
from echo_api.notify import bot

OLD, NEW = crypto.generate_key(), crypto.generate_key()
ID = uuid.uuid4()

# модуль, строка, столбцы с привязкой, которой шифрует рабочий код
CASES = {
    "ai_keys": (ai_keys, PlatformSecret(id=ID, base_url="https://ai.example/v1"),
                {"key_enc": ("platform", "ai_gateway", f"key|{ID}|https://ai.example/v1")}),
    "bot": (bot, PlatformSecret(id=ID, base_url="https://api.telegram.org"),
            {"key_enc": ("platform", "telegram_notify", f"key|{ID}|https://api.telegram.org")}),
    "connections": (connections, Connection(client_id=ID, provider="google"),
                    {"access_token_enc": (ID, "google", "access"), "refresh_token_enc": (ID, "google", "refresh")}),
    "mfa": (mfa, UserTotp(user_id=ID), {"secret_enc": (ID, "totp", "secret"), "pending_enc": (ID, "totp", "secret")}),
    "passwords": (passwords, UserPassword(user_id=ID), {"hash_enc": (ID, "password", "hash")}),
    "repo": (repo_access, RepoAccess(client_id=ID, repo="Owner/Site"),
             {"token_enc": (ID, repo_access.PROVIDER, repo_access._aad_field("Owner/Site"))}),
    "vk": (vk_access, VkChannelAccess(client_id=ID, group_id=77),
           {"token_enc": (ID, vk_access.PROVIDER, vk_access._field(77))}),
    "threads": (threads_access, ThreadsChannelAccess(client_id=ID, user_id="77"),
                {"token_enc": (ID, threads_access.PROVIDER, threads_access._field("77"))}),
    "threads_app": (threads_app, ThreadsApp(id=1), {"secret_enc": ("platform", "threads_app", "secret")}),
    "wp": (wp_credentials, WpCredential(client_id=ID, site_url="https://site.example", username="echo"),
           {"app_password_enc": (ID, wp_credentials.PROVIDER,
                                 wp_credentials._aad_field("https://site.example", "echo"))}),
}


class Rows:
    """База с одной строкой: помнит запрос, запись и откат."""

    def __init__(self, *rows):
        self.rows, self.done = rows, []

    def scalars(self, query):
        self.locked = " FOR UPDATE" in str(query)
        return self.rows

    def commit(self):
        self.done.append("commit")

    def rollback(self):
        self.done.append("rollback")


def test_leads_and_their_mail_are_both_rewrapped(db, monkeypatch):
    """Заявка держит два шифра в двух таблицах: контакт и почту."""
    keys(monkeypatch, OLD)
    report, item = uuid.uuid4(), uuid.uuid4()
    db.add(AuditReport(id=report, key_sha256="a" * 64, host="a.ru", url="https://a.ru", status="done",
                       contact_kind="phone", contact_enc=crypto.encrypt("+7", report, "audit", "contact"),
                       consent_version="2026-12-30", lead_at=now(), lead_status="new"))
    db.flush()
    db.add(AuditMail(id=item, report_id=report, state="sent",
                     email_enc=crypto.encrypt("a@b.ru", item, "audit", "email")))
    db.commit()
    keys(monkeypatch, NEW, OLD)
    assert audit_service.rewrap_all(db) == (2, 0) and audit_service.rewrap_all(db) == (0, 0)
    keys(monkeypatch, NEW)
    db.expire_all()
    assert crypto.decrypt(db.get(AuditMail, item).email_enc, item, "audit", "email") == "a@b.ru"
    assert crypto.decrypt(db.get(AuditReport, report).contact_enc, report, "audit", "contact") == "+7"


def keys(monkeypatch, current, previous=None):
    monkeypatch.setenv("TOKEN_ENC_KEY", current)
    monkeypatch.delenv("TOKEN_ENC_KEY_PREV", raising=False)
    if previous:
        monkeypatch.setenv("TOKEN_ENC_KEY_PREV", previous)


@pytest.mark.parametrize("name", CASES)
def test_every_table_is_readable_with_the_new_key_alone(monkeypatch, name):
    module, row, bound = CASES[name]
    keys(monkeypatch, OLD)
    for column, aad in bound.items():
        setattr(row, column, crypto.encrypt("секрет " + column, *aad))
    keys(monkeypatch, NEW, OLD)
    db = Rows(row)
    assert module.rewrap_all(db) == (len(bound), 0) and db.done == ["commit"] and db.locked
    keys(monkeypatch, NEW)
    assert all(crypto.decrypt(getattr(row, c), *aad) == "секрет " + c for c, aad in bound.items())
    assert module.rewrap_all(Rows(row)) == (0, 0)  # второй раз перешифровывать нечего


def test_unreadable_value_is_kept_and_does_not_stop_the_rest(monkeypatch):
    keys(monkeypatch, OLD)
    bad, empty, good = (UserTotp(user_id=uuid.uuid4()) for _ in range(3))
    bad.secret_enc = crypto.encrypt("чужая строка", ID, "totp", "secret")
    good.pending_enc = crypto.encrypt("свой", good.user_id, "totp", "secret")  # первый столбец пуст
    kept = bad.secret_enc
    keys(monkeypatch, NEW, OLD)
    assert mfa.rewrap_all(Rows(bad, empty, good)) == (1, 1)
    assert bad.secret_enc == kept and empty.secret_enc is None


@pytest.mark.parametrize("name", CASES)
def test_without_a_key_nothing_is_written(monkeypatch, name):
    module, row, bound = CASES[name]
    keys(monkeypatch, OLD)
    for column, aad in bound.items():
        setattr(row, column, crypto.encrypt("x", *aad))
    keys(monkeypatch, "")
    db = Rows(row)
    with pytest.raises(crypto.KeyUnavailable):
        module.rewrap_all(db)
    assert db.done == ["rollback"]


def test_rows_of_every_state_are_selected(db, monkeypatch):
    """На настоящей базе: отобраны и строки, требующие действия, начатая настройка TOTP, второй столбец после
    нечитаемого первого, а ключ другого вида не тронут."""
    keys(monkeypatch, OLD)
    client, user, gate, tg = (uuid.uuid4() for _ in range(4))
    db.add_all([Client(id=client, name="a", slug="a"),
                AppUser(id=user, yandex_uid="1", yandex_login="a", display_name="a")])
    db.flush()
    db.add_all([
        Connection(client_id=client, provider="google", provider_uid="", status="needs_action", access_token_enc=b"x",
                   refresh_token_enc=crypto.encrypt("google", client, "google", "refresh")),
        RepoAccess(client_id=client, repo="Owner/Site", status="needs_action", reason="token_invalid",
                   token_last4="abcd", consented_at=now(),
                   token_enc=crypto.encrypt("repo", client, repo_access.PROVIDER,
                                            repo_access._aad_field("Owner/Site"))),
        UserTotp(user_id=user, pending_enc=crypto.encrypt("totp", user, "totp", "secret"), pending_at=now()),
        PlatformSecret(id=gate, kind="ai_gateway", name="g", base_url="https://ai.example/v1",
                       key_enc=crypto.encrypt("ai", "platform", "ai_gateway", f"key|{gate}|https://ai.example/v1")),
        PlatformSecret(id=tg, kind="telegram_notify", name="t", base_url="https://api.telegram.org",
                       key_enc=crypto.encrypt("bot", "platform", "telegram_notify",
                                              f"key|{tg}|https://api.telegram.org")),
    ])
    db.commit()
    keys(monkeypatch, NEW, OLD)
    assert connections.rewrap_all(db) == (1, 1)
    assert [m.rewrap_all(db) for m in (repo_access, mfa, bot, ai_keys)] == [(1, 0)] * 4
