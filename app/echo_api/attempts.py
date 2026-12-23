"""Номер попытки подключения (WordPress и GitHub, Issue #1206): поздний ответ внешнего сервиса не затирает более
новое решение человека.

Внешняя проверка идет до 25 секунд без блокировки строки, а возврат с чужого сайта до 10 минут. За это время в другом
окне доступ могли заменить, отключить, проверить заново или сменить адрес сайта. Поэтому каждая попытка берет номер в
начале (`start`), а перед записью под блокировкой строки сверяет его:
- attempt_seq: последний выданный номер;
- changed_seq: номер последнего сохранения, отключения или смены сайта. Подключение, начатое раньше, не сохраняется;
- checked_seq: номер последнего записанного итога проверки, при подключении новый (не меньше changed_seq). Итог
  проверки, начатой раньше, не записывается, даже если пароль или ключ тот же.
Подключение сверяется только с changed_seq: проверка прежнего доступа не отменяет замену, начатую до нее.
"""
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session


def ensure(db: Session, model, client_id, row) -> None:
    """Строки нет: создать пустую (статус revoked), чтобы было где считать попытки."""
    if row is not None:
        return
    try:
        with db.begin_nested():
            db.add(model(client_id=client_id, status="revoked"))
    except IntegrityError:
        pass  # параллельный запрос уже создал строку


def start(db: Session, model, client_id, *where, **values) -> int:
    """Номер новой попытки или 0, если условие where не выполнено. С commit: номер виден другим запросам сразу."""
    got = db.scalar(update(model).where(model.client_id == client_id, *where)
                    .values(attempt_seq=model.attempt_seq + 1, **values).returning(model.attempt_seq)
                    .execution_options(synchronize_session=False))
    db.commit()
    return got or 0


def changed(model) -> dict:
    """Значения UPDATE при отключении и смене сайта: все начатые раньше подключения и проверки устарели."""
    number = model.attempt_seq + 1
    return {"attempt_seq": number, "changed_seq": number, "checked_seq": number}


def refused(model) -> dict:
    """Значения UPDATE, когда публикатор или настройка получили отказ сервиса: устарели начатые раньше проверки,
    а подключение с новым паролем или ключом продолжается."""
    number = model.attempt_seq + 1
    return {"attempt_seq": number, "checked_seq": number}


def saved(row, attempt: int) -> None:
    """Подключение сохранено (строка заблокирована, attempt сверен). changed_seq это начало попытки: подключение,
    начатое позже, остается годным. checked_seq новый: доступ проверили только что, а не в начале (уход на GitHub длится
    до 10 минут), поэтому итог любой проверки, начатой до сохранения, уже старый."""
    row.changed_seq = attempt
    row.checked_seq = row.attempt_seq = max(row.attempt_seq or 0, attempt) + 1


def number(text: str) -> int | None:
    """Номер попытки из state до проверки подписи: чужая строка не должна уронить запрос (int() не берет 5000 цифр)."""
    return int(text) if len(text) <= 9 and text.isascii() and text.isdigit() else None
