"""Очистка заявок бесплатного аудита по сроку хранения (Issue #202): `python -m echo_api.audit_retention`.

Раз в сутки таймер echo-audit-retention (ops/systemd): обнуляет заявки старше 365 дней (контакт, согласие, статус),
удаляет отчеты без заявки старше 30 дней и записывает отметку прогона (по ней админка разрешает включить сбор
контактов). Идемпотентно, безопасно запускать вручную. Два прогона одновременно не идут (advisory-блокировка).
В журнал печатаются только числа. Код выхода 1 при сбое базы: unit помечается failed и это видно в systemctl.
"""
import logging
import sys

from sqlalchemy import text

from echo_api import audit_leads, audit_service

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
            return {"expired": expired, "still_expired": left}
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
