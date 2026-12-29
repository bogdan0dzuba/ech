"""Проверка копии базы: читаются ли зашифрованные токены ключом TOKEN_ENC_KEY (Issue #18).

`python -m echo_api.backup_check` с теми же переменными, что у службы, но с DATABASE_URL ВОССТАНОВЛЕННОЙ базы
(`echo-ctl backup-token-check ИМЯ_БАЗЫ`). Только чтение: транзакция READ ONLY, ничего не перешифровывается и не
записывается, значения токенов и ключей не печатаются, только счетчики по видам.
Копия базы без ключа бесполезна (клиенты подключают Яндекс заново), поэтому проверка восстановления на боевых данных
должна расшифровать реальные значения (токены Яндекса, ключи ИИ, токен бота, контакты заявок аудита,
пароли приложений WordPress, пароли входа по решению 900, секреты второго фактора админов) тем же ключом, что стоит на
сервере. Новое поле *_enc в моделях обязано попасть и сюда, и в rewrap: сторож app/tests/test_enc_coverage.py.
Коды выхода: 0 все прочитано и данные были; 1 есть нечитаемые поля (ключ не тот); 2 ключа нет или он неверной формы
(проверяется до чтения базы, пустая база не скрывает неверный ключ); 3 нет данных для проверки: в базе нет зашифрованных
значений ИЛИ сама проверка не удалась (нет подключения, схема копии не совпадает с кодом релиза): печатается только имя
класса ошибки. Сбой проверки не выдается за «нечитаемые поля»: это разные причины и разные действия.
"""
import sys

from sqlalchemy import select, text

from echo_api import (
    ai_keys,
    bank_income,
    crypto,
    repo_access,
    threads_access,
    threads_app,
    vk_access,
    vk_reader,
    wp_credentials,
)
from echo_api.connections import PROVIDER, PROVIDERS
from echo_api.database import session_factory
from echo_api.models import (
    AuditMail,
    AuditReport,
    BankFeed,
    Connection,
    PlatformSecret,
    RepoAccess,
    ThreadsApp,
    ThreadsChannelAccess,
    UserPassword,
    UserTotp,
    VkChannelAccess,
    VkReaderKey,
    WpCredential,
)
from echo_api.notify import bot as notify_bot
from echo_api.sales import SalesEvent, SalesNote


def check(db) -> dict:
    """Счетчики {вид: (проверено, нечитаемо)}. KeyUnavailable поднимается наружу."""
    db.execute(text("SET TRANSACTION READ ONLY"))
    out = {"yandex": [0, 0], "google": [0, 0], "ai_gateway": [0, 0], "telegram_notify": [0, 0], "vk_service": [0, 0],
           "audit_contact": [0, 0], "sales_note": [0, 0], "sales_step": [0, 0],
           "wordpress": [0, 0], "repo_token": [0, 0], "password": [0, 0], "vk_group": [0, 0],
           "totp": [0, 0], "bank": [0, 0], "threads": [0, 0], "threads_app": [0, 0]}

    def probe(kind, blob, client, provider, field):
        out[kind][0] += 1
        try:
            crypto.decrypt(blob, client, provider, field)
        except crypto.KeyUnavailable:
            raise
        except crypto.CryptoError:
            out[kind][1] += 1

    for conn in db.scalars(select(Connection).where(Connection.access_token_enc.is_not(None))):
        for field, attr in (("access", "access_token_enc"), ("refresh", "refresh_token_enc")):
            blob = getattr(conn, attr)
            if blob is not None:
                if conn.provider not in PROVIDERS:  # неизвестный сервис: код релиза его не знает, считаем нечитаемым
                    out[PROVIDER][0] += 1
                    out[PROVIDER][1] += 1
                    continue
                probe(conn.provider, blob, conn.client_id, conn.provider, field)
    for rep in db.scalars(select(AuditReport).where(AuditReport.contact_enc.is_not(None))):  # контакты заявок аудита
        probe("audit_contact", rep.contact_enc, rep.id, "audit", "contact")
    for item in db.scalars(select(AuditMail)):  # почта в этих заявках (echo_api.lead_mail)
        probe("audit_mail", item.email_enc, item.id, "audit", "email")
    for note in db.scalars(select(SalesNote)):  # заметки по заявкам (Issue #1671)
        probe("sales_note", note.body_enc, note.id, "audit", "note")
    for sale in db.scalars(select(SalesEvent).where(SalesEvent.step_enc.is_not(None))):  # следующий шаг по заявке
        probe("sales_step", sale.step_enc, sale.report_id, "audit", "step")
    for row in db.scalars(select(WpCredential).where(WpCredential.app_password_enc.is_not(None))):  # решение 76
        probe("wordpress", row.app_password_enc, row.client_id, wp_credentials.PROVIDER,
              wp_credentials._aad_field(row.site_url, row.username))
    for row in db.scalars(select(RepoAccess).where(RepoAccess.token_enc.is_not(None))):  # решение 131
        probe("repo_token", row.token_enc, row.client_id, repo_access.PROVIDER, repo_access._aad_field(row.repo))
    for row in db.scalars(select(VkChannelAccess).where(VkChannelAccess.token_enc.is_not(None))):  # Issue #1131
        probe("vk_group", row.token_enc, row.client_id, vk_access.PROVIDER, vk_access._field(row.group_id))
    for row in db.scalars(select(ThreadsChannelAccess).where(ThreadsChannelAccess.token_enc.is_not(None))):
        probe("threads", row.token_enc, row.client_id, threads_access.PROVIDER, threads_access._field(row.user_id))
    for row in db.scalars(select(ThreadsApp)):  # секрет приложения Meta
        probe("threads_app", row.secret_enc, threads_app.AAD_CLIENT, threads_app.KIND, threads_app.FIELD)
    for row in db.scalars(select(UserPassword)):  # пароли входа (решение 900): строка argon2id под ключом
        probe("password", row.hash_enc, row.user_id, "password", "hash")
    for row in db.scalars(select(UserTotp)):  # второй фактор админов (Issue #64, аудит A3-06)
        for blob in (row.secret_enc, row.pending_enc):
            if blob is not None:
                probe("totp", blob, row.user_id, "totp", "secret")
    for row in db.scalars(select(BankFeed)):  # токен банка (Issue #1595)
        probe("bank", row.token_enc, *bank_income.AAD)
    for row in db.scalars(select(PlatformSecret)):
        if row.kind == ai_keys.KIND:
            probe("ai_gateway", row.key_enc, ai_keys.AAD_CLIENT, ai_keys.KIND, ai_keys._field(row.id, row.base_url))
        elif row.kind == notify_bot.KIND:
            probe("telegram_notify", row.key_enc, notify_bot.AAD_CLIENT, notify_bot.KIND,
                  notify_bot._field(row.id, row.base_url))
    for row in db.scalars(select(VkReaderKey)):
        probe("vk_service", row.key_enc, vk_reader.AAD_CLIENT, vk_reader.KIND, vk_reader.FIELD)
    return {k: tuple(v) for k, v in out.items()}


def main() -> int:
    try:
        crypto._key()  # ключ проверяется ДО чтения базы: неверный ключ на пустой базе это 2, а не 3
        crypto._previous_key()
        with session_factory()() as db:
            res = check(db)
            db.rollback()
    except crypto.KeyUnavailable as e:
        print(f"ключ: {e}")
        return 2
    except Exception as e:  # noqa: BLE001 - подключение, схема старее кода, нет модуля: только имя класса, без текста (в нем может быть адрес и пароль)
        print(f"ИТОГ: нет данных: проверка не выполнена ({type(e).__name__}), это не значит, что токены нечитаемы")
        return 3
    total = sum(c for c, _ in res.values())
    bad = sum(b for _, b in res.values())
    for kind, (c, b) in res.items():
        print(f"{kind}: проверено {c}, нечитаемых {b}")
    if bad:
        print(f"ИТОГ: нечитаемых полей {bad}: копия базы не сочетается с ключом на сервере")
        return 1
    if total == 0:
        print("ИТОГ: нет данных: в базе нет зашифрованных значений, расшифровку проверить нечем")
        return 3
    print(f"ИТОГ: прочитано полей {total}, нечитаемых 0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
