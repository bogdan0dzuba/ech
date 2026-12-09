"""Запуск публикатора: `python -m echo_api.publishing status|run` (таймер echo-publisher, ARCHITECTURE.md).

Площадки к боевому запуску пока не подключены (LiveSource ничего не отдает): нет хранилища пароля приложения
WordPress, условия этапа 3 Тильды не закрыты, у Telegram нет мастера канала (#110) (токен бота один, в кабинете, решение 54),
адрес блога клиента не хранится в базе.
Поэтому `run` сейчас только переводит зависшие попытки в unknown и шлет оповещения; живых публикаций нет.
Без ECHO_MARKER_SECRET публикатор не стартует.
"""
import sys
from datetime import timedelta

from sqlalchemy import func, select

from echo_api.database import session_factory
from echo_api.models import Publication

from .marker import MarkerSecretMissing, marker_secret_from_env
from .publisher import Publisher, stderr_notifier, utcnow


class LiveSource:
    """Боевые адаптеры по подключениям клиента. Подключение площадки к этому классу: отдельный PR с двумя
    независимыми проверками (решение 38)."""

    def get(self, db, client_id, channel):
        return None


def status() -> int:
    with session_factory()() as db:
        rows = db.execute(select(Publication.status, func.count()).group_by(Publication.status)).all()
        stale = db.scalar(select(func.count()).select_from(Publication).where(
            Publication.status == "unknown", Publication.attempt_started_at < utcnow() - timedelta(hours=24)))
    for name, n in sorted(rows):
        print("%s %d" % (name, n))
    print("unknown_over_24h %d" % stale)
    return 0


def run() -> int:
    try:
        secret = marker_secret_from_env()
    except MarkerSecretMissing as e:
        print(str(e), file=sys.stderr)
        return 2
    report = Publisher(session_factory(), LiveSource(), stderr_notifier, secret=secret).run_once()
    for name, n in sorted(report.counts.items()):
        print("%s %d" % (name, n))
    return 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["status"]:
        return status()
    if argv == ["run"]:
        return run()
    print("python -m echo_api.publishing status|run", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
