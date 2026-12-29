"""Отправка писем через Яндекс Postbox (SMTP, 587 STARTTLS). Решение владельца 09.12.2026: Postbox, не Resend (152-ФЗ).

Модуль сам ничего не рассылает: его вызывает код уведомлений с согласием или транзакционного письма по запросу.
Без ключей (`POSTBOX_KEY_ID`, `POSTBOX_KEY_SECRET`, `POSTBOX_FROM`) отправка отказывает с MailDisabled.
Адреса и тексты писем в журналы не пишутся.
"""
import os
import re
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.policy import EmailPolicy
from email.utils import formataddr, formatdate, make_msgid

HOST = "postbox.cloud.yandex.net"
PORT = 587
TIMEOUT = 15
SUPPORT = "info@echo-ai.tech"  # ящик для ответов людей (Beget); у адреса отправителя noreply@ ящика нет
SENDER_NAME = "Echo AI"  # как в кабинете и на сайте (web/src/brand.ts), Issue #696
# один адрес без пробелов, скобок и кавычек; кириллические домены клиенты вводят в punycode
_LABEL = r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_LOCAL = r"[A-Za-z0-9_%+-]+(\.[A-Za-z0-9_%+-]+)*"  # без точки в начале, в конце и двух точек подряд
ADDRESS = re.compile(r"^(?=.{1,64}@)%s@(%s\.)+[A-Za-z]{2,63}$" % (_LOCAL, _LABEL))


class MailError(RuntimeError):
    """Прием письма не подтвержден. Текст без адреса и без содержимого."""


class MailRejected(MailError):
    """Известный отказ Postbox: письмо не принято."""


class MailDisabled(MailError):
    """Ключей Postbox нет: отправка выключена."""


class MailBlocked(MailRejected):
    """Postbox отклонил ключ или отправителя: не уйдет ни это письмо, ни следующие."""


class MailUnreachable(MailError):
    """До передачи письма дело не дошло (соединение, TLS, вход): письмо точно не ушло, следующее тоже не уйдет."""


@dataclass(frozen=True)
class MailConfig:
    key_id: str
    key_secret: str
    sender: str  # адрес отправителя, созданный в Postbox, например noreply@echo-ai.tech

    @classmethod
    def from_env(cls) -> "MailConfig":
        key_id = os.getenv("POSTBOX_KEY_ID", "").strip()
        secret = os.getenv("POSTBOX_KEY_SECRET", "").strip()
        sender = os.getenv("POSTBOX_FROM", "").strip()
        if not (key_id and secret and sender):
            raise MailDisabled("Postbox не настроен")
        if not ADDRESS.fullmatch(sender):
            raise MailDisabled("POSTBOX_FROM: нужен один адрес вида noreply@echo-ai.tech")
        return cls(key_id, secret, sender)


def valid_address(value) -> bool:
    return isinstance(value, str) and len(value) <= 254 and ADDRESS.fullmatch(value) is not None


class _Policy(EmailPolicy):
    """Ссылку отписки не переносим и не кодируем: длинное слово стандартная политика превращает в =?utf-8?q?...?=, и
    почтовая служба ссылки в нем не видит."""

    def fold(self, name, value):
        if name.lower() == "list-unsubscribe":
            return "%s: %s%s" % (name, value, self.linesep)
        return super().fold(name, value)

    def fold_binary(self, name, value):
        if name.lower() == "list-unsubscribe":
            return self.fold(name, value).encode("ascii")
        return super().fold_binary(name, value)


POLICY = _Policy()
_LINK = re.compile(r"https?://[A-Za-z0-9.:-]+/[A-Za-z0-9/_.?=&%-]{1,400}")


def build(config: MailConfig, to: str, subject: str, text: str, html: str | None = None,
          unsubscribe: str | None = None, reply_to: str | None = None) -> EmailMessage:
    """html: тот же текст с оформлением. unsubscribe: ссылка отписки в один шаг (RFC 8058), только у писем, от которых
    можно отказаться; у кодов входа, писем о безопасности и приглашений ее нет. reply_to: кому уйдет ответ, если не
    команде (обращение клиента приходит нам, отвечаем мы ему)."""
    if not valid_address(to):
        raise MailError("Неверный адрес получателя")
    if reply_to is not None and not valid_address(reply_to):
        raise MailError("Неверный адрес для ответа")
    if not subject or len(subject) > 200 or "\n" in subject or "\r" in subject:
        raise MailError("Неверная тема письма")
    if not text or len(text) > 20000:
        raise MailError("Неверный текст письма")
    if html is not None and not 0 < len(html) <= 100_000:  # Gmail обрезает письмо больше 102 КБ
        raise MailError("Неверное оформление письма")
    if unsubscribe is not None and not _LINK.fullmatch(unsubscribe):
        raise MailError("Неверная ссылка отписки")
    msg = EmailMessage(policy=POLICY)
    msg["From"] = formataddr((SENDER_NAME, config.sender))
    msg["To"] = to
    msg["Reply-To"] = reply_to or SUPPORT
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain=config.sender.rsplit("@", 1)[1])
    msg["Auto-Submitted"] = "auto-generated"  # автоответчики на такое письмо не отвечают
    if unsubscribe is not None:
        msg["List-Unsubscribe"] = "<%s>" % unsubscribe
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg.set_content(text)
    if html is not None:
        msg.add_alternative(html, subtype="html")
    return msg


def send(to: str, subject: str, text: str, config: MailConfig | None = None, smtp_class=smtplib.SMTP, *,
         html: str | None = None, unsubscribe: str | None = None, reply_to: str | None = None) -> None:
    """Отправить одно письмо. Ошибки сети и отказ сервера: MailError без адреса и без ответа сервера целиком.

    Если MailError брошен, письмо могло не уйти; повторять вслепую можно только при отказе до отправки
    (ключ, адрес отправителя или получателя). Сбой при закрытии соединения после приема письма не считается ошибкой.
    """
    config = config or MailConfig.from_env()
    msg = build(config, to, subject, text, html, unsubscribe, reply_to)
    handed = False  # письмо начали передавать: с этого места сбой не говорит, ушло ли оно
    try:
        smtp = smtp_class(HOST, PORT, timeout=TIMEOUT)
        try:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(config.key_id, config.key_secret)
            handed = True
            smtp.send_message(msg)
        finally:
            try:
                smtp.quit()
            except (smtplib.SMTPException, OSError):
                pass  # письмо уже принято или соединение и так оборвано
    except smtplib.SMTPAuthenticationError:
        raise MailBlocked("Postbox отклонил ключ") from None
    except smtplib.SMTPSenderRefused:
        raise MailBlocked("Postbox отклонил адрес отправителя: проверьте адрес и DKIM в Postbox") from None
    except smtplib.SMTPRecipientsRefused:
        raise MailRejected("Postbox отклонил адрес получателя") from None
    except smtplib.SMTPDataError as e:
        if 400 <= e.smtp_code < 600:
            raise MailRejected("Postbox отклонил письмо") from None
        raise MailError("Прием письма не подтвержден") from None
    except (smtplib.SMTPException, OSError) as e:
        kind = MailError if handed else MailUnreachable
        raise kind("Postbox недоступен или отклонил письмо: %s" % type(e).__name__) from None
