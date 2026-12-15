"""Проверка копии базы: читаются ли зашифрованные токены ключом TOKEN_ENC_KEY (Issue #18).

`python -m echo_api.backup_check` с теми же переменными, что у службы, но с DATABASE_URL ВОССТАНОВЛЕННОЙ базы
(`echo-ctl backup-token-check ИМЯ_БАЗЫ`). Только чтение: транзакция READ ONLY, ничего не перешифровывается и не
записывается, значения токенов и ключей не печатаются, только счетчики по видам.
Копия базы без ключа бесполезна (клиенты подключают Яндекс заново), поэтому проверка восстановления на боевых данных
должна расшифровать реальные значения (токены Яндекса, ключи ИИ, токен бота, контакты заявок аудита,
пароли приложений WordPress) тем же ключом, что стоит на сервере.
С параметром `--live` (`echo-ctl connections-check`, боевая база) дополнительно печатаются счетчики подключений
по сервису и статусу и возраст последней проверки живости (`connection.checked_at`: продвигается только если работает
суточный таймер echo-token-health); имена, адреса и идентификаторы клиентов не печатаются. Это доказательство того, что
подключения клиентов сохранились после выката, перезапуска и смены ключа.
Коды выхода: 0 все прочитано и данные были; 1 есть нечитаемые поля (ключ не тот); 2 ключа нет или он неверной формы
(проверяется до чтения базы, пустая база не скрывает неверный ключ); 3 нет данных для проверки: в базе нет зашифрованных
значений ИЛИ сама проверка не удалась (нет подключения, схема копии не совпадает с кодом релиза): печатается только имя
класса ошибки. Сбой проверки не выдается за «нечитаемые поля»: это разные причины и разные действия.
"""
import sys
from datetime import datetime, timezone

from sqlalchemy import func, select, text

from echo_api import ai_keys, crypto, wp_credentials
from echo_api.connections import PROVIDER, PROVIDERS
from echo_api.database import session_factory
from echo_api.models import AuditReport, Connection, PlatformSecret, WpCredential
from echo_api.notify import bot as notify_bot


def check(db) -> dict:
    """Счетчики {вид: (проверено, нечитаемо)}. KeyUnavailable поднимается наружу."""
    db.execute(text("SET TRANSACTION READ ONLY"))
    out = {"yandex": [0, 0], "google": [0, 0], "ai_gateway": [0, 0], "telegram_notify": [0, 0], "audit_contact": [0, 0],
           "wordpress": [0, 0]}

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
    for row in db.scalars(select(WpCredential).where(WpCredential.app_password_enc.is_not(None))):  # решение 76
        probe("wordpress", row.app_password_enc, row.client_id, wp_credentials.PROVIDER,
              wp_credentials._aad_field(row.site_url, row.username))
    for row in db.scalars(select(PlatformSecret)):
        if row.kind == ai_keys.KIND:
            probe("ai_gateway", row.key_enc, ai_keys.AAD_CLIENT, ai_keys.KIND, ai_keys._field(row.id, row.base_url))
        elif row.kind == notify_bot.KIND:
            probe("telegram_notify", row.key_enc, notify_bot.AAD_CLIENT, notify_bot.KIND,
                  notify_bot._field(row.id, row.base_url))
    return {k: tuple(v) for k, v in out.items()}


def _hours(ts, now: datetime) -> float:
    ts = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    return max(0.0, (now - ts).total_seconds() / 3600)


def live_summary(db, now: datetime | None = None) -> list[str]:
    """Строки сводки живых подключений (только чтение): сервис, статусы, возраст последней проверки живости."""
    now = now or datetime.now(timezone.utc)
    counts: dict[str, dict[str, int]] = {}
    grouped = (select(Connection.provider, Connection.status, func.count())
               .group_by(Connection.provider, Connection.status))
    for provider, status, n in db.execute(grouped):
        counts.setdefault(provider, {})[status] = n
    if not counts:
        return ["подключений в базе нет"]
    lines = []
    for provider in sorted(counts):
        st = ", ".join(f"{k}={v}" for k, v in sorted(counts[provider].items()))
        newest, oldest, never = db.execute(
            select(func.max(Connection.checked_at), func.min(Connection.checked_at),
                   func.count().filter(Connection.checked_at.is_(None))).where(
                Connection.provider == provider, Connection.status != "revoked")).one()
        if newest is None:
            age = "проверка живости: нет данных (таймер еще не отработал)"
        else:
            # MIN пропускает NULL: непроверенные считаем отдельно, иначе отчет выглядел бы исправным
            age = (f"проверка живости: последняя {_hours(newest, now):.1f} ч назад"
                   f", самая давняя {_hours(oldest, now):.1f} ч назад"
                   + (f", ни разу не проверено: {never}" if never else ""))
        lines.append(f"подключения {provider}: {st}; {age}")
    return lines


def main() -> int:
    live = "--live" in sys.argv[1:]
    try:
        crypto._key()  # ключ проверяется ДО чтения базы: неверный ключ на пустой базе это 2, а не 3
        crypto._previous_key()
        with session_factory()() as db:
            res = check(db)
            summary = []
            if live:  # сводка справочная: ее сбой не должен прятать итог расшифровки
                try:
                    summary = live_summary(db)
                except Exception as e:  # noqa: BLE001 - только имя класса, без текста
                    db.rollback()
                    db.execute(text("SET TRANSACTION READ ONLY"))
                    summary = [f"сводка подключений: нет данных ({type(e).__name__})"]
            db.rollback()
    except crypto.KeyUnavailable as e:
        print(f"ключ: {e}")
        return 2
    except Exception as e:  # noqa: BLE001 - подключение, схема старее кода, нет модуля: только имя класса, без текста (в нем может быть адрес и пароль)
        print(f"ИТОГ: нет данных: проверка не выполнена ({type(e).__name__}), это не значит, что токены нечитаемы")
        return 3
    for line in summary:
        print(line)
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
