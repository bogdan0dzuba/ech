"""Служба замера нейросетей (Issue #662): таймер echo-ai-probe раз в час (ops/systemd). Пока замер выключен режимом
сервера или флагом суперадмина, запуск сразу выходит без записей и запросов. Второй запуск рядом тоже выходит сразу."""
import logging
import sys
import time

from sqlalchemy import text

from echo_api import ai_probe_runner

log = logging.getLogger("echo_api.ai_probe")
LOCK_KEY = 662_001
HARD_STOP = 150 * 60  # секунд на запуск; TimeoutStartSec службы 3 часа


def run(factory, **kw) -> dict:
    """Блокировка сессионная и держится на отдельном соединении, как в `audit_retention`."""
    engine = factory.kw["bind"]
    with engine.connect() as lock:
        if not lock.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}):
            lock.commit()
            return {"busy": 1}
        lock.commit()
        try:
            return dict(ai_probe_runner.run_due(factory, hard_stop=time.monotonic() + HARD_STOP, **kw))
        finally:
            lock.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})
            lock.commit()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from echo_api.database import session_factory

    try:
        result = run(session_factory())
    except Exception as exc:  # база недоступна и т. п.: в журнал только тип
        log.error("Замер нейросетей упал: %s", type(exc).__name__)
        return 1
    print("итог: " + ", ".join("%s=%d" % kv for kv in sorted(result.items())))
    return 1 if result.get("error") else 0


if __name__ == "__main__":
    sys.exit(main())
