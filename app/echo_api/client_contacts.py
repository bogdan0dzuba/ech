"""Контакты клиента и состояние почты владельца (поручение владельца 18.12.2026, раздел «Клиенты», п. 1; решение 949).

Что где хранится (новых сущностей нет, миграция 0093 добавляет колонки):
- компания: `client.name`;
- владелец: человек с ролью owner (`membership`), его имя `app_user.display_name`;
- основная почта владельца: `app_user.email`, только подтвержденная кодом из письма, это и способ входа;
- почта из Яндекс ID: `app_user.yandex_email`, ее отдал Яндекс по праву login:email (выключатель ECHO_YANDEX_EMAIL);
  Яндекс сам отвечает за адрес, но кодом мы его не проверяли, поэтому способом входа он не становится;
- контакт для связи по клиенту: `client.contact_name`, `contact_email`, `contact_phone` (задает админ с разделом
  «Клиенты»; перенос из приглашения клиента отложен, решение 949). Контактная почта не способ входа и не подтверждается.

Правила (поручение владельца): фиктивных адресов не создавать; аккаунты по совпадению почты или домена не связывать и
не объединять (здесь ничего не ищется по адресу, связывание только кодом в «Настройках», auth_service.link_identity);
нет данных = null, а не пустая строка.
"""
import re
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import access, email_auth
from echo_api.models import AppUser, Client, EmailChallenge, now
from echo_api.name_chars import has_format_char

NAME_MAX = 200
PHONE_MAX = 32
_PHONE = re.compile(r"\+?[0-9][0-9 ()\-]{4,30}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

# Состояние почты владельца для админки (различать по поручению владельца):
OWNER_ABSENT = "absent"  # у клиента нет ни одного человека
NO_EMAIL = "no_email"  # владелец есть, почту он не указал (и Яндекс ее не отдал)
PENDING = "pending"  # владелец ввел адрес в «Настройках», код из письма еще не введен
YANDEX_ONLY = "yandex_only"  # подтвержденной кодом почты нет, есть адрес из Яндекс ID
VERIFIED = "verified"  # подтвержденная кодом почта есть


class ContactError(ValueError):
    """bad_name, bad_email, bad_phone."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def clean_name(value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ContactError("bad_name")
    text = " ".join(value.split())
    if not text:
        return None
    if has_format_char(text) or len(text) > NAME_MAX or _CONTROL.search(text) or "@" in text or "://" in text:
        raise ContactError("bad_name")  # имя, а не адрес или ссылка
    return text


def clean_email(value) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    email = email_auth.normalize_email(value)
    if email is None:
        raise ContactError("bad_email")
    return email


def clean_phone(value) -> str | None:
    """Телефон как ввели: цифры, пробел, плюс в начале, скобки, дефис; от 5 цифр. Формат страны не угадываем."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ContactError("bad_phone")
    text = " ".join(value.split())
    if not text:
        return None
    if len(text) > PHONE_MAX or not _PHONE.fullmatch(text) or sum(c.isdigit() for c in text) < 5:
        raise ContactError("bad_phone")
    return text


_UNSET = object()


def set_contacts(db: Session, client: Client, *, name=_UNSET, email=_UNSET, phone=_UNSET,
                 by: uuid.UUID | None = None) -> bool:
    """Записать контакт клиента (без commit). Поле, которое не передано, не меняется; None или пустая строка стирают.
    Вернуть, изменилось ли что-то. Ошибка формата: ContactError (ничего не записано).

    Этой же функцией пользуется регистрация по приглашению (перенос контакта из приглашения)."""
    new = {}
    if name is not _UNSET:
        new["contact_name"] = clean_name(name)
    if email is not _UNSET:
        new["contact_email"] = clean_email(email)
    if phone is not _UNSET:
        new["contact_phone"] = clean_phone(phone)
    changed = [k for k, v in new.items() if getattr(client, k) != v]
    if not changed:
        return False
    for k in changed:
        setattr(client, k, new[k])
    client.contact_updated_at, client.contact_updated_by = now(), by
    return True


def contacts(client: Client) -> dict | None:
    """Контакт для экрана; null, если ничего не задано."""
    if not (client.contact_name or client.contact_email or client.contact_phone):
        return None
    return {"name": client.contact_name, "email": client.contact_email, "phone": client.contact_phone,
            "updated_at": client.contact_updated_at.isoformat() if client.contact_updated_at else None}


def referrer(db: Session, client: Client) -> dict | None:
    """Кто из сотрудников привел клиента. Человек мог уже уйти из команды: имя остается."""
    user = db.get(AppUser, client.referred_by) if client.referred_by else None
    return {"id": str(user.id), "name": access.staff_name(user)} if user else None


def name_known(user: AppUser) -> bool:
    """Имя человека известно: его дал Яндекс ID. При входе по почте имя это часть адреса до @ (auth_service), это не
    имя, и экран пишет «имя не указано»; привязка Яндекс ID и смена почты такое имя заменяют
    (auth_service._set_identity)."""
    if user.email:
        return user.display_name != (user.email.split("@", 1)[0][:200] or "Клиент")
    return True


def pending_ids(db: Session, user_ids, at: datetime | None = None) -> set[uuid.UUID]:
    """Люди, у которых сейчас ждет ввода код привязки почты (адрес введен в «Настройках», код не введен, срок не
    вышел). Сам адрес не отдается: он не подтвержден."""
    ids = list(user_ids)
    if not ids:
        return set()
    at = at or datetime.now(UTC)
    return set(db.scalars(select(EmailChallenge.user_id).where(
        EmailChallenge.purpose == "link", EmailChallenge.user_id.in_(ids), EmailChallenge.used_at.is_(None),
        EmailChallenge.expires_at > at)).all())


def email_state(user: AppUser | None, pending: bool) -> str:
    if user is None:
        return OWNER_ABSENT
    if user.email:
        return VERIFIED
    if pending:
        return PENDING
    if user.yandex_email:
        return YANDEX_ONLY
    return NO_EMAIL
