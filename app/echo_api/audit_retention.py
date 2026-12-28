"""Очистка заявок бесплатного аудита по сроку хранения (Issue #202): `python -m echo_api.audit_retention`.

Раз в сутки таймер echo-audit-retention (ops/systemd): обнуляет заявки старше 365 дней (контакт, согласие, статус),
удаляет отчеты без заявки старше 30 дней (проверки сотрудников для продажи старше 365), очищает тексты ответов нейросетей старше 400 дней (Issue #658), агрегаты визитов роботов нейросетей
старше 400 дней (Issue #611), приглашения клиентов через 30 дней после срока (Issue #997) и
записывает отметку прогона (по ней админка разрешает включить сбор контактов). Идемпотентно, безопасно запускать вручную. Два прогона одновременно не идут (advisory-блокировка).
В журнал печатаются только числа. Код выхода 1 при сбое базы: unit помечается failed и это видно в systemctl.
"""
import logging
import sys

from sqlalchemy import text

from echo_api import ai_bots_store, ai_probe_store, audit_leads, audit_service, client_invites

LOCK_KEY = 55_202  # pg_advisory_lock: один прогон за раз (55_001 занят очередью аудита)
log = logging.getLogger("echo_api.audit_retention")


def run(factory) -> dict:
    """Один прогон. factory: sessionmaker. Блокировка сессионная и держится на отдельном соединении (как в
    token_health): сессия работы может менять соединения между транзакциями."""
    engine = factory.kw["bind"]
    with engine.connect() as lock:
        if not lock.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}):
            lock.commit()
            return {"busy": 1}
        lock.commit()
        try:
            with factory() as db:
                expired = audit_leads.purge_expired(db)
                audit_service.housekeeping(db)  # отчеты без заявки и счетчики лимитов; заявки повторно не трогает
                left = audit_leads.expired_count(db)
                audit_leads.beat(db)
                # тексты ответов нейросетей старше 400 дней (Issue #658): признаки и числа остаются; пока замеров нет, 0
                ai_texts = ai_probe_store.purge_expired_texts(db)
                # агрегаты визитов роботов нейросетей старше 400 дней (Issue #611, решение 152 предв.)
                ai_bots = ai_bots_store.purge_expired(db)
                # приглашения клиентов: почта и контакт человека, который не вошел (Issue #997)
                invites, contacts = client_invites.purge_expired(db)
                db.commit()
            return {"expired": expired, "still_expired": left, "ai_texts_purged": ai_texts, "ai_bot_rows_purged": ai_bots,
                    "invites_purged": invites, "invite_contacts_cleared": contacts}
        finally:
            lock.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})
            lock.commit()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from echo_api.database import session_factory

    try:
        result = run(session_factory())
    except Exception as exc:  # база недоступна и т. п.: без сообщения сбой был бы виден только кодом выхода
        log.error("Очистка заявок аудита упала: %s", type(exc).__name__)
        return 1
    print("итог: " + ", ".join("%s=%d" % kv for kv in sorted(result.items())))
    return 1 if result.get("still_expired") else 0


if __name__ == "__main__":
    sys.exit(main())
