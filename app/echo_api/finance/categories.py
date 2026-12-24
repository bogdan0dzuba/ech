"""Статьи ДДС: стартовый набор и статья перевода (docs/ADMIN.md, раздел 5). Для маршрутов и для чтения из банка."""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import access
from echo_api.finance.models import FinCategory

TRANSFER = "Перевод между счетами"
STARTER = (
    ("Оплата от клиента", "in", "operating"),
    ("Прочие поступления", "in", "operating"),
    ("Проценты по счетам", "in", "operating"),
    ("Подписки и сервисы ИИ", "out", "operating"),
    ("Хостинг и домены", "out", "operating"),
    ("Налоги и взносы", "out", "operating"),
    ("Реклама и маркетинг", "out", "operating"),
    ("Подрядчики и услуги", "out", "operating"),
    ("Комиссии банка", "out", "operating"),
    ("Прочие расходы", "out", "operating"),
    ("Вывод владельцу", "out", "financing"),
    ("Взнос владельца", "in", "financing"),
    (TRANSFER, "transfer", "operating"),
)


def lock(db: Session) -> None:
    """Создание и переименование статей идут по очереди: проверка «имя занято» без гонки (уникального индекса нет)."""
    db.execute(select(func.pg_advisory_xact_lock(69_001)))


def seed(db: Session, actor) -> bool:
    """Стартовый набор, только пока статей нет совсем. Под lock, commit за вызвавшим."""
    if db.scalar(select(FinCategory.id).limit(1)) is not None:
        return False
    for i, (name, direction, section) in enumerate(STARTER):
        db.add(FinCategory(name=name, direction=direction, dds_section=section, sort=(i + 1) * 10))
    db.flush()
    access.audit(db, actor, "finance.category_seed", "", count=len(STARTER))
    return True


def transfer(db: Session) -> FinCategory | None:
    """Действующая статья перевода между своими счетами. Статей нет: заводит стартовый набор. None: статью перевода
    выключили или удалили из набора, тогда переводы размечает человек."""
    lock(db)
    seed(db, None)
    return db.scalar(select(FinCategory).where(FinCategory.direction == "transfer", FinCategory.is_active)
                     .order_by(FinCategory.sort, FinCategory.id).limit(1))
