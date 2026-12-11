"""Проверка копии базы: читаются ли зашифрованные токены ключом TOKEN_ENC_KEY (Issue #18).

`python -m echo_api.backup_check` с теми же переменными, что у службы, но с DATABASE_URL ВОССТАНОВЛЕННОЙ базы
(`echo-ctl backup-token-check ИМЯ_БАЗЫ`). Только чтение: транзакция READ ONLY, ничего не перешифровывается и не
записывается, значения токенов и ключей не печатаются, только счетчики по видам.
Копия базы без ключа бесполезна (клиенты подключают Яндекс заново), поэтому проверка восстановления на боевых данных
должна расшифровать реальные значения (токены Яндекса, ключи ИИ, токен бота, контакты заявок аудита)
тем же ключом, что стоит на сервере.
Коды выхода: 0 все прочитано и данные были; 1 есть нечитаемые поля; 2 ключа нет или он неверной формы;
3 нет данных для проверки (в базе нет зашифрованных значений): это не «все хорошо».
"""
import sys

from sqlalchemy import select, text

from echo_api import ai_keys, crypto
from echo_api.connections import PROVIDER
from echo_api.database import session_factory
from echo_api.models import AuditReport, Connection, PlatformSecret
from echo_api.notify import bot as notify_bot


def check(db) -> dict:
    """Счетчики {вид: (проверено, нечитаемо)}. KeyUnavailable поднимается наружу."""
    db.execute(text("SET TRANSACTION READ ONLY"))
    out = {"yandex": [0, 0], "ai_gateway": [0, 0], "telegram_notify": [0, 0], "audit_contact": [0, 0]}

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
                probe("yandex", blob, conn.client_id, PROVIDER, field)
    for rep in db.scalars(select(AuditReport).where(AuditReport.contact_enc.is_not(None))):  # контакты заявок аудита
        probe("audit_contact", rep.contact_enc, rep.id, "audit", "contact")
    for row in db.scalars(select(PlatformSecret)):
        if row.kind == ai_keys.KIND:
            probe("ai_gateway", row.key_enc, ai_keys.AAD_CLIENT, ai_keys.KIND, ai_keys._field(row.id, row.base_url))
        elif row.kind == notify_bot.KIND:
            probe("telegram_notify", row.key_enc, notify_bot.AAD_CLIENT, notify_bot.KIND,
                  notify_bot._field(row.id, row.base_url))
    return {k: tuple(v) for k, v in out.items()}


def main() -> int:
    try:
        with session_factory()() as db:
            res = check(db)
            db.rollback()
    except crypto.KeyUnavailable as e:
        print(f"ключ: {e}")
        return 2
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
