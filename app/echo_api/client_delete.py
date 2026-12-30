"""Исполнение одобренной заявки на удаление данных клиента (Issue #627, PR 2 плана; docs/DATA-DELETION.md, разделы
5.1-5.4; решение 139).

    python -m echo_api.client_delete list                  # одобренные заявки: id клиента, номер заявки, окно
    python -m echo_api.client_delete revoke CLIENT_REF --request НОМЕР  # одобрение было при выключенном флаге
    python -m echo_api.client_delete dry-run CLIENT_REF
    python -m echo_api.client_delete apply CLIENT_REF --request НОМЕР --backup-at ISO [--overdue]
    python -m echo_api.client_delete verify CLIENT_REF

CLIENT_REF это id клиента (deletion_request.client_ref). Вывод без значений: только таблицы, числа строк, даты и
коды; ни имен, ни почт, ни slug, ни адресов.

ВЫКЛЮЧЕНО ПО УМОЛЧАНИЮ. `apply` и отзыв доступов при одобрении работают только при ECHO_CLIENT_DELETE_APPLY=1
(execution_enabled). Юридический разбор сделан 28.12.2026 (раздел 9), но исполнение необратимо: флаг ставится только на
время одной команды и по слову владельца; сухой прогон и проверка работают всегда (только чтение).

Что проверяет `apply` до первого изменения:
1. заявка approved, клиент существует и еще не заглушка;
2. окно исполнения (раздел 5.1): не раньше 7 дней после одобрения и не позже 25-го дня от подачи; если 7 дней после
   одобрения выходят за 25-й день, исполнение разрешено сразу; после 25-го дня только с --overdue (просрочка в акте);
3. свежая копия базы: --backup-at не старше часа (копию делает и проверяет обертка echo-ctl; сам Python
   копию проверить не может);
4. сухой прогон того же часа: числа строк совпадают с планом, записанным dry-run (иначе отказ: данные менялись).

Отзыв внешних доступов (deletion_revoke) идет при одобрении; если флаг тогда был выключен, его делает команда
`revoke` до сухого прогона, а `apply` без отзыва отказывает (revoke_required).
Шаги `apply`: одна транзакция под блокировкой строки клиента (новые строки клиента ждут ее и не появятся посреди
удаления): выгрузка журнала для акта, удаление строк по DELETE_ORDER, удаление людей без других клиентов,
обезличивание журналов, заглушка клиента, заявка done с датой исполнения, запись deletion.executed. Акт и выгрузка
журнала шифруются ключом владельца (age, получатель ECHO_DELETION_AGE_RECIPIENT) до фиксации транзакции, открытый
текст на диск не пишется. На сервере команду запускает `echo-ctl client-delete` («Запуск API»).
"""
import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, func, select, text, union, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from echo_api import (  # noqa: F401  (proposals и service_activation: модели их таблиц, команда запускается без API)
    access,
    ai_probe_store,
    client_slug,
    proposals,
    sales,
    service_activation,
    team_project,
)
from echo_api.database import Base
from echo_api.deletion_revoke import Gateways, live_access, needs_retry, revoke_all
from echo_api.deletion_rules import (
    DELETE,
    DELETE_ORDER,
    DELETION_RULES,
    FINANCE_DELETE,
    KEEP_FINANCE,
    PERSON,
    PERSON_ORDER,
    REMAINS,
)
from echo_api.finance import finance_db
from echo_api.models import (
    AccessGrant,
    AppUser,
    AuditLog,
    AuditReport,
    BriefExport,
    Client,
    Consent,
    DeletionRequest,
    Membership,
    PlatformAuditLog,
    PlatformSetting,
    SupportSession,
)
from echo_api.publishing import restore_guard

FLAG_ENV = "ECHO_CLIENT_DELETE_APPLY"
RECIPIENT_ENV = "ECHO_DELETION_AGE_RECIPIENT"
ACTS_DIR_ENV = "ECHO_DELETION_ACTS_DIR"
PLANS_DIR_ENV = "ECHO_DELETION_PLANS_DIR"
AGE_BIN_ENV = "ECHO_AGE_BIN"
DEFAULT_ACTS_DIR = "/var/lib/echo/admin/deletion-acts"
DEFAULT_PLANS_DIR = "/var/lib/echo/admin/deletion-plans"

WAIT_AFTER_APPROVAL = timedelta(days=7)  # окно на возврат заявки super_admin (раздел 5.1)
LAST_DAY = timedelta(days=25)  # позже только с --overdue
LEGAL_DAYS = timedelta(days=30)  # срок ст. 21 152-ФЗ от подачи заявки (docs/DATA-DELETION.md, В1)
FRESH = timedelta(hours=1)  # сухой прогон и копия не старше часа
# число строк этих таблиц меняется само (вход, коды из письма) и в сверку с планом не входит
VOLATILE = ("user_session", "email_challenge")
_RECIPIENT = re.compile(r"age1[0-9a-z]{58}")
STUB_PREFIX = "deleted-"
# реквизиты акта (приказ № 179, п. 3), те же на сайте. Адреса в открытом репозитории нет: его вписывают в акт
OPERATOR = "индивидуальный предприниматель Дзюба Богдан Александрович, ИНН 780457701365, ОГРНИП 325784700177463"
SYSTEM = "база данных сервиса Echo AI (echo-ai.tech)"


class DeleteError(RuntimeError):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(code if not detail else "%s: %s" % (code, detail))
        self.code, self.detail = code, detail


def execution_enabled() -> bool:
    """Флаг исполнения: строго «1». На сервере выключен: исполнение только по слову владельца (раздел 9)."""
    return os.getenv(FLAG_ENV, "") == "1"


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value else None


# ------------------------------------------------------------------ заявка и окно


def approved_request(db: Session, client_ref: str, lock: bool = False) -> DeletionRequest:
    query = select(DeletionRequest).where(DeletionRequest.client_ref == client_ref,
                                          DeletionRequest.status == "approved")
    row = db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise DeleteError("not_approved", "нет одобренной заявки для этого клиента")
    if row.client_id is None:
        raise DeleteError("client_gone", "клиента заявки нет в базе")
    return row


def window(req: DeletionRequest) -> tuple[datetime, datetime]:
    """(начало, последний день без --overdue). Окно не бывает пустым (раздел 5.1, шаг 2)."""
    last = req.created_at + LAST_DAY
    start = req.decided_at + WAIT_AFTER_APPROVAL
    if start > last:
        start = req.decided_at
    return start, last


def check_window(req: DeletionRequest, at: datetime, overdue: bool) -> dict:
    start, last = window(req)
    if at < start:
        raise DeleteError("window_not_open", "исполнение не раньше %s" % _iso(start))
    late = at > last
    if late and not overdue:
        raise DeleteError("overdue_flag_required", "прошел 25-й день от подачи: подтвердите просрочку --overdue")
    over = (at - (req.created_at + LEGAL_DAYS)).total_seconds()
    days_over = max(0, math.ceil(over / 86400))
    return {"window_start": _iso(start), "last_day": _iso(last), "after_25th_day": late,
            "days_after_submission": (at - req.created_at).days, "days_over_30": days_over}


# ------------------------------------------------------------------ люди и счет строк


@dataclass
class People:
    delete: list = field(default_factory=list)  # id людей, которые удаляются целиком
    membership_only: int = 0  # состоят в других клиентах или админы: уходит только членство
    emails: list = field(default_factory=list)
    identities: list = field(default_factory=list)


def _persons(client_id):
    """Люди проекта: участники и те, кто входил в него как клиент, но потом ему закрыли вход (решение 1688). Без
    проекта человек сам заявку на удаление подать не может, его аккаунт и почта остались бы навсегда (Issue #1689)."""
    return union(
        select(Membership.user_id).where(Membership.client_id == client_id),
        select(AccessGrant.used_by).where(AccessGrant.invited_client_id == client_id, AccessGrant.used_by.is_not(None)),
        select(AuditLog.actor_user_id).where(AuditLog.client_id == client_id, AuditLog.action == "client.joined",
                                             AuditLog.actor_user_id.is_not(None)))


def _awaited(db: Session, user: AppUser, client_id) -> bool:
    """Человека, который уже не участник, ждут в другом проекте: его аккаунт еще нужен."""
    return db.scalar(access._active(select(AccessGrant.id).where(
        AccessGrant.kind != "signup", AccessGrant.identity.in_(access.keys_for(user)),
        AccessGrant.invited_client_id.is_distinct_from(client_id))).limit(1)) is not None


def people(db: Session, client_id, lock: bool = False) -> People:
    """Человек удаляется целиком, только если он обычный клиент (не админ) и не состоит в других клиентах.
    lock (исполнение): строки людей под FOR UPDATE до подсчета других членств. Вступление в другого клиента ждет эту
    блокировку (внешний ключ на app_user), поэтому человек, вступивший в другого клиента, не удалится каскадом
    вместе с новым членством (приемка PR 680, С3): либо он виден подсчету, либо ждет конца исполнения."""
    out = People()
    members = set(db.scalars(select(Membership.user_id).where(Membership.client_id == client_id)))
    persons = sorted(db.scalars(_persons(client_id)))
    if lock and persons:
        db.execute(select(AppUser.id).where(AppUser.id.in_(persons)).order_by(AppUser.id).with_for_update())
    for uid in persons:
        user = db.get(AppUser, uid)
        others = db.scalar(select(func.count()).select_from(Membership).where(
            Membership.user_id == uid, Membership.client_id != client_id))
        if user is None or user.platform_role != "client" or others or (
                uid not in members and _awaited(db, user, client_id)):
            out.membership_only += uid in members
            continue
        out.delete.append(uid)
        if user.email:
            out.emails.append(user.email)
            ident = access.identity_of(user.email)
            if ident:
                out.identities.append(ident)
        if user.yandex_login:
            ident = access.identity_of(user.yandex_login)
            if ident:
                out.identities.append(ident)
    out.identities = sorted(set(out.identities))
    return out


def _project_rows(name: str, cid):
    table = _table(name)
    if name == "audit_proposal":
        return table.c.audit_report_id.in_(sales.reports_for_deletion(cid))
    if name in ("sales_note", "audit_mail"):
        return table.c.report_id.in_(sales.reports_for_deletion(cid))
    if name == "sales_event":
        return (table.c.client_id == cid) | table.c.report_id.in_(sales.reports_for_deletion(cid))
    return table.c.client_id == cid


def _table(name: str):
    return Base.metadata.tables[name]


# записи журнала платформы о клиенте; у записей ввода оплат (payment.*) подробности остаются: в них нет ПДн (id клиента,
# флаги), а деньги хранятся по сроку группы И и след ввода не должен терять связь с заглушкой (приемка PR 680, С5)
# пересборка недельного отчета записана по имени проекта, а не по id (weekly_report.rebuild)
_AUDIT_MATCH = ("((object_id = :cid OR detail->>'client_id' = :cid) AND action NOT LIKE 'payment.%'"
                " OR action = 'weekly_report.rebuild' AND object_id = ANY(:slugs))")


def _platform_rows(db: Session, client_id) -> int:
    slugs = _old_slugs(db, db.get_one(Client, client_id))
    return db.scalar(text("SELECT count(*) FROM platform_audit_log WHERE " + _AUDIT_MATCH),
                     {"cid": str(client_id), "slugs": slugs})


def _person_where(name: str, ppl: People, client_id):
    t = _table(name)
    if name == "app_user":
        return t.c.id.in_(ppl.delete)
    if name == "email_challenge":
        return (t.c.user_id.in_(ppl.delete)) | (t.c.email.in_(ppl.emails))
    if name == "access_grant":
        # и приглашения в этот проект, даже использованные: в них почта, контакт и комментарий (Issue #997)
        # почта на Яндексе и логин это один ключ: приглашение, по которому вошел другой аккаунт, остается ему
        mine = t.c.used_by.is_(None) | t.c.used_by.in_(ppl.delete)
        return (t.c.identity.in_(ppl.identities) & mine) | (t.c.invited_client_id == client_id)
    return t.c.user_id.in_(ppl.delete)


def counts(db: Session, req: DeletionRequest, ppl: People | None = None) -> dict:
    """Число строк по каждой таблице, которой коснется исполнение. Только числа."""
    cid = req.client_id
    ppl = ppl or people(db, cid)
    tables = {}
    for name in DELETE_ORDER:
        tables[name] = db.scalar(select(func.count()).select_from(_table(name)).where(_project_rows(name, cid)))
    for name in PERSON_ORDER:
        tables[name] = db.scalar(select(func.count()).select_from(_table(name)).where(_person_where(name, ppl, cid)))
    tables["client"] = 1
    tables["brief_export"] = db.scalar(select(func.count()).select_from(BriefExport).where(
        BriefExport.client_ref == req.client_ref))
    tables["platform_audit_log"] = _platform_rows(db, cid)
    tables["deletion_request"] = db.scalar(select(func.count()).select_from(DeletionRequest).where(
        (DeletionRequest.client_id == cid) | (DeletionRequest.client_ref == req.client_ref)))
    tables.update(finance_db.client_deletion_counts(db, cid))  # хранимые деньги и удаляемые правила плательщика
    return {"tables": tables, "people": {"delete": len(ppl.delete), "membership_only": ppl.membership_only}}


def _stable(plan_counts: dict) -> dict:
    tables = {k: v for k, v in plan_counts["tables"].items() if k not in VOLATILE}
    return {"tables": tables, "people": plan_counts["people"]}


# ------------------------------------------------------------------ план сухого прогона


def _plans_dir() -> Path:
    return Path(os.getenv(PLANS_DIR_ENV, DEFAULT_PLANS_DIR))


def _private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def dry_run(db: Session, client_ref: str, at: datetime | None = None, save: bool = True) -> dict:
    """Только чтение базы. Пишет план (числа, без значений) для сверки в apply того же часа."""
    at = at or datetime.now(UTC)
    req = approved_request(db, client_ref)
    client = db.get(Client, req.client_id)
    if client is None or client.status == "deleted":
        raise DeleteError("already_deleted", "клиент уже заглушка")
    plan = {"schema": 1, "request_id": str(req.id), "client_ref": client_ref, "made_at": _iso(at),
            "counts": counts(db, req), "window": dict(zip(("start", "last_day"), map(_iso, window(req)))),
            "revoked": req.revoked_at is not None, "live_access": live_access(db, req.client_id),
            "execution_enabled": execution_enabled()}
    db.rollback()
    if save:
        path = _private_dir(_plans_dir()) / ("%s.json" % req.id)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(plan, ensure_ascii=False, sort_keys=True))
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    return plan


def load_plan(req: DeletionRequest, at: datetime) -> dict:
    path = _plans_dir() / ("%s.json" % req.id)
    try:
        plan = json.loads(path.read_text())
    except (OSError, ValueError):
        raise DeleteError("no_plan", "сначала dry-run") from None
    made = datetime.fromisoformat(plan.get("made_at", ""))
    if plan.get("request_id") != str(req.id) or not (at - FRESH <= made <= at + timedelta(minutes=1)):
        raise DeleteError("plan_stale", "сухой прогон старше часа или от другой заявки: повторите dry-run")
    return plan


# ------------------------------------------------------------------ акт


def journal(db: Session, client_id) -> list:
    """Выгрузка журнала для акта (приказ 179): вид события, дата, роль; без текстов, причин и id людей."""
    rows = [{"source": "audit_log", "action": a, "at": _iso(t), "role": r} for a, t, r in db.execute(
        select(AuditLog.action, AuditLog.created_at, AuditLog.actor_role).where(AuditLog.client_id == client_id)
        .order_by(AuditLog.created_at, AuditLog.id))]
    rows += [{"source": "support_session", "action": "support.view", "at": _iso(c), "ended_at": _iso(e),
              "role": "admin"} for c, e in db.execute(
        select(SupportSession.created_at, SupportSession.ended_at).where(SupportSession.client_id == client_id)
        .order_by(SupportSession.created_at))]
    return rows


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def subjects(db: Session, client: Client, ppl: People) -> dict:
    """Кого касается акт (приказ № 179, п. 3 «в»: ФИО или иная информация, относящаяся к определенному лицу). Почта и
    логин только хешем: по обращению человека его строку находят, посчитав хеш названного им адреса, а сам акт не
    становится новой копией стертого. Факты согласий остаются здесь: строки consent удаляются вместе с человеком."""
    out = []
    for user in db.scalars(select(AppUser).where(AppUser.id.in_(ppl.delete)).order_by(AppUser.id)):
        keys = access.keys_for(user) | {access.identity_lenient(user.yandex_email)}
        out.append({"user_id": str(user.id), "identity_sha256": sorted(_sha(k) for k in keys if k),
                    "consents": [{"kind": k, "version": v, "at": _iso(t)} for k, v, t in db.execute(
                        select(Consent.kind, Consent.version, Consent.accepted_at).where(Consent.user_id == user.id)
                        .order_by(Consent.accepted_at, Consent.id))]})
    contact = access.identity_lenient(client.contact_email)
    return {"client_ref": str(client.id), "people": out, "contact_sha256": _sha(contact) if contact else None,
            # телефон не хешируем: его хеш подбирается перебором номеров, поэтому только то, что он был
            "contact_fields": [what for what, value in (("имя", client.contact_name), ("почта", client.contact_email),
                                                        ("телефон", client.contact_phone)) if value],
            "note": "SHA-256 ключа строчными буквами: «email:адрес», а для входа и ящика Яндекса «ya:логин», где логин "
                    "без части после «+» и с дефисами вместо точек"}


def act_text(act: dict) -> str:
    """Акт для подписи (текст). Реквизиты по приказу Роскомнадзора № 179, п. 3 (docs/DATA-DELETION.md, раздел 5.4)."""
    lines = [
        "АКТ об уничтожении персональных данных",
        "",
        "Оператор: %s" % act["operator"],
        "Адрес оператора: ____________________",
        "Информационная система: %s" % act["system"],
        "Заявка: %s" % act["request_id"],
        "Клиент (номер в системе): %s" % act["client_ref"],
        "Причина: заявка владельца клиента на удаление данных",
        "Подана: %s; одобрена: %s; исполнена: %s" % (act["submitted_at"], act["approved_at"], act["executed_at"]),
        "Дней от подачи: %s; сверх 30 дней: %s; после 25-го дня: %s" % (
            act["timing"]["days_after_submission"], act["timing"]["days_over_30"],
            "да" if act["timing"]["after_25th_day"] else "нет"),
        "Исполнитель: %s" % act["executor"],
        "",
        "Субъекты персональных данных (%s):" % act["subject"]["note"],
    ]
    for person in act["subject"]["people"]:
        lines.append("- %s: %s; согласия: %s" % (
            person["user_id"], ", ".join(person["identity_sha256"]) or "адреса не было",
            ", ".join("%s %s от %s" % (c["kind"], c["version"], c["at"]) for c in person["consents"]) or "нет"))
    if act["subject"]["contact_fields"]:
        lines.append("- контакт клиента (%s): %s" % (", ".join(act["subject"]["contact_fields"]),
                                                     act["subject"]["contact_sha256"] or "почты не было"))
    lines += ["", "Уничтоженные и обезличенные данные (категории без значений, число записей):"]
    for item in act["categories"]:
        lines.append("- [%s] %s: %s, записей %d" % (item["group"], item["what"], item["action"], item["rows"]))
    lines += ["", "Люди: удалено аккаунтов %d, только членство %d" % (act["people"]["delete"],
                                                                     act["people"]["membership_only"]),
              "", "Отзыв внешних доступов (%s):" % (act["revoked_at"] or "не было")]
    for key, value in sorted((act["revoke"] or {}).items()):
        lines.append("- %s: %s" % (key, json.dumps(value, ensure_ascii=False, sort_keys=True)))
    lines += ["", "Что сохраняется и почему:"]
    for item in (k for k in act["kept"] if k["rows"] != 0):
        lines.append("- %s: %s" % (item["what"], item["why"]))
    lines += ["", "Способ: удаление и обезличивание записей базы данных одной транзакцией; отзыв доступов у внешних "
                  "сервисов; файлы на диске, копии и внешние места: отдельными шагами (docs/DATA-DELETION.md, "
                  "разделы 5.2, 6, 7, 8).",
              "", "Выгрузка из журнала регистрации событий: %d записей (в машинном акте)." % len(act["journal"]),
              "", "Уничтожил (ФИО, должность): ____________________",
              "Подпись: ____________________   Дата: ____________"]
    return "\n".join(lines) + "\n"


def _age(recipient: str, data: bytes, out: Path) -> None:
    subprocess.run([os.getenv(AGE_BIN_ENV, "age"), "-r", recipient, "-o", str(out)], input=data, check=True,
                   timeout=60, capture_output=True)


def _act_files(request_id, executed_at: str, acts_dir: Path) -> list:
    """Имена двух файлов акта. Время исполнения в имени то же, что в заявке, поэтому акт несостоявшейся попытки
    с актом исполненного удаления не спутать."""
    base = "act-%s-%s" % (request_id, executed_at[:19].replace(":", "").replace("-", ""))
    return [acts_dir / (base + suffix) for suffix in (".json.age", ".txt.age")]


def finish_act(req: DeletionRequest, acts_dir: Path) -> bool:
    """Связь пропала на самой фиксации: удаление прошло, а акт остался под временным именем. Дать ему итоговое.
    True: оба файла акта этой заявки на месте."""
    finals = _act_files(req.id, _iso(req.executed_at) or "", acts_dir)
    for final in finals:
        found = [] if final.exists() else list(acts_dir.glob(".tmp-%s.*" % final.name))
        if len(found) == 1:
            os.replace(found[0], final)
    return all(final.exists() for final in finals)


def seal_act(act: dict, recipient: str, acts_dir: Path) -> list:
    """Зашифровать акт (JSON и текст) ключом владельца во временные файлы рядом с итоговыми. Открытый текст
    на диск не пишется: идет в age через stdin. Возвращает [(временный путь, итоговый путь)]."""
    _private_dir(acts_dir)
    names = _act_files(act["request_id"], act["executed_at"], acts_dir)
    out = []
    try:
        for final, payload in zip(names, (json.dumps(act, ensure_ascii=False, sort_keys=True, indent=1),
                                          act_text(act)), strict=True):
            fd, tmp = tempfile.mkstemp(prefix=".tmp-%s." % final.name, dir=acts_dir)
            os.close(fd)
            out.append((Path(tmp), final))
            _age(recipient, payload.encode("utf-8"), Path(tmp))
            os.chmod(tmp, 0o600)
    except Exception:
        for tmp, _ in out:
            Path(tmp).unlink(missing_ok=True)
        raise
    return out


# ------------------------------------------------------------------ исполнение


def _stub_slug(client_id) -> str:
    return STUB_PREFIX + hashlib.sha256(str(client_id).encode()).hexdigest()[:8]


def _old_slugs(db: Session, client: Client) -> list:
    """Текущий и прежние slug клиента (журнал переименований client.slug): их убираем из путей журнала выгрузок."""
    slugs = {client.slug}
    for detail in db.scalars(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "client.slug",
                                                                    PlatformAuditLog.object_id == str(client.id))):
        for key in ("old", "new"):
            value = (detail or {}).get(key)
            if isinstance(value, str) and value:
                slugs.add(value)
    return sorted(slugs, key=len, reverse=True)


def _scrub_path(path: str, slugs: list, stub: str) -> str:
    for slug in slugs:
        path = re.sub(r"(?<![A-Za-z0-9_-])%s(?![A-Za-z0-9_-])" % re.escape(slug), stub, path)
    return path


def apply(db: Session, client_ref: str, *, backup_at: datetime, overdue: bool = False, at: datetime | None = None,
          recipient: str | None = None, acts_dir: Path | None = None) -> dict:
    if not execution_enabled():
        raise DeleteError("disabled", "исполнение выключено (%s не 1): нужно слово владельца на эту заявку" % FLAG_ENV)
    at = at or datetime.now(UTC)
    recipient = recipient if recipient is not None else os.getenv(RECIPIENT_ENV, "")
    if not _RECIPIENT.fullmatch(recipient or ""):
        raise DeleteError("no_recipient", "нужен открытый ключ владельца age в %s" % RECIPIENT_ENV)
    acts_dir = acts_dir or Path(os.getenv(ACTS_DIR_ENV, DEFAULT_ACTS_DIR))
    if not (at - FRESH <= backup_at <= at + timedelta(minutes=1)):
        raise DeleteError("backup_stale", "копия базы старше часа или в будущем: сначала свежая проверенная копия")

    req = approved_request(db, client_ref)
    timing = check_window(req, at, overdue)
    live = live_access(db, req.client_id)
    if needs_retry(req) or live:  # отзыв меняет строки клиента: он идет до сухого прогона, отдельной командой
        db.rollback()
        raise DeleteError("revoke_required", "сначала revoke, затем dry-run (полного отзыва не было%s)" % (
            "" if not live else "; действующий доступ: " + ", ".join(live)))
    plan = load_plan(req, at)
    request_id = req.id

    # одна транзакция: строка клиента под FOR UPDATE, новые строки клиента ждут ее
    # люди раньше клиента, как смена адреса сайта и отключение канала. Запись, которая держит клиента и потом ссылается
    # на человека (контакты клиента, привязка аудита), может прервать исполнение: все откатится, повтор после dry-run
    db.execute(select(AppUser.id).where(AppUser.id.in_(_persons(req.client_id))).order_by(AppUser.id).with_for_update())
    client = db.scalar(select(Client).where(Client.id == req.client_id).with_for_update())
    req = approved_request(db, client_ref, lock=True)
    if client is None or client.status == "deleted":
        db.rollback()
        raise DeleteError("already_deleted", "клиент уже заглушка")
    cid = client.id
    # повтор под блокировкой: новая строка доступа ссылается на client и ждет FOR UPDATE, проверка выше могла опоздать
    live = live_access(db, cid)
    if needs_retry(req) or live:
        db.rollback()
        raise DeleteError("revoke_required", "доступ подключен во время исполнения: revoke, затем dry-run (%s)" % (
            ", ".join(live) or "отзыв не завершен"))
    ppl = people(db, cid, lock=True)
    now_counts = counts(db, req, ppl)
    if _stable(now_counts) != _stable(plan["counts"]):
        db.rollback()
        raise DeleteError("plan_mismatch", "числа строк изменились после сухого прогона: повторите dry-run")
    events, subject = journal(db, cid), subjects(db, client, ppl)
    slugs = _old_slugs(db, client)
    stub = _stub_slug(cid)

    # До стирания событий запоминаем, какие действующие заявки относятся к проекту.
    # Чужие заявки с исправленной старой привязкой сохраняют свой контакт и свой отчет.
    linked = list(db.scalars(sales.reports_for_deletion(cid).with_for_update()))
    # исходный срез сайта база отдает только транзакции, которая назвала его клиента (миграция 0164)
    db.execute(select(func.set_config("echo.client_delete", str(cid), True)))
    ai_probe_store.keep_spend(db, cid)
    done = finance_db.delete_client_links(db, cid)
    for name in DELETE_ORDER:
        t = _table(name)
        done[name] = db.execute(delete(t).where(_project_rows(name, cid))
                                .execution_options(synchronize_session=False)).rowcount
        if name == "sales_event" and linked:
            db.execute(update(AuditReport).where(AuditReport.id.in_(linked))
                       .values(contact_kind=None, contact_enc=None, consent_version=None,
                               lead_at=None, lead_status=None, page=None, is_test=False)
                       .execution_options(synchronize_session=False))
    for name in PERSON_ORDER:
        done[name] = db.execute(delete(_table(name)).where(_person_where(name, ppl, cid))).rowcount
    for name in DELETE_ORDER + FINANCE_DELETE + tuple(n for n in PERSON_ORDER if n not in VOLATILE):
        if done[name] != now_counts["tables"][name]:
            db.rollback()
            raise DeleteError("cascade_mismatch", "таблица %s: удалено не столько, сколько посчитано" % name)

    for row in db.scalars(select(BriefExport).where(BriefExport.client_ref == client_ref)):
        row.path = _scrub_path(row.path, slugs, stub)
    done["brief_export"] = now_counts["tables"]["brief_export"]
    done["platform_audit_log"] = db.execute(
        text("UPDATE platform_audit_log SET detail = '{}'::jsonb, "
             "object_id = CASE WHEN action = 'weekly_report.rebuild' THEN :cid ELSE object_id END WHERE "
             + _AUDIT_MATCH), {"cid": str(cid), "slugs": slugs}).rowcount
    done.update(finance_db.erase_client_text(db, cid))
    # общий проект команды хранится номером в настройке без внешнего ключа (решение 1240)
    db.execute(delete(PlatformSetting).where(PlatformSetting.key == team_project.SETTING,
                                             PlatformSetting.value == str(cid)))
    done["deletion_request"] = db.execute(update(DeletionRequest).where(
        (DeletionRequest.client_id == cid) | (DeletionRequest.client_ref == client_ref)).values(note=None)).rowcount
    restore_guard.forget_client(db, slugs)
    req.status, req.executed_at = "done", at
    client.name = "Клиент удален %s" % at.astimezone(UTC).date().isoformat()
    # читаемое имя (решение 825) не освобождается без следа: другой клиент с тем же сайтом получил бы папку
    # content/<имя>/ удаленного; в журнал только sha256 имени, не само имя (client_slug._was_used_by_other)
    for old in slugs:
        if not client_slug.RANDOM_RE.fullmatch(old) and not client_slug.STUB_RE.fullmatch(old):
            db.add(PlatformAuditLog(actor_user_id=None, actor_role="system", action=client_slug.RELEASED,
                                    object_id="", detail={"sha": client_slug.released_sha(old)}))
    client.slug = stub
    client.status, client.status_changed_at = "deleted", at
    client.publishing_paused_at = client.publishing_paused_reason = None
    client.publishing_paused_by = client.publishing_paused_role = None
    client.site_off_at = client.site_off_by = None
    # контакт для связи (миграция 0093, решение 949): имя, почта, телефон это ПДн
    client.contact_name = client.contact_email = client.contact_phone = None
    client.contact_updated_at = client.contact_updated_by = client.referred_by = None
    client.dzen_url = client.social_chosen = None
    client.strategy_month_articles = None
    client.strategy_month_override = client.strategy_month_override_reason = None  # причина свободный текст (З3, 0077)
    client.strategy_month_override_at = client.strategy_month_override_by = None
    client.strategy_month_override_legacy = False
    done["client"] = 1
    db.add(PlatformAuditLog(actor_user_id=None, actor_role="system", action="deletion.executed",
                            object_id=client_ref, detail={"request_id": str(request_id)}))

    categories = []
    for name, n in sorted(done.items(), key=lambda kv: (DELETION_RULES[kv[0]].group, kv[0])):
        r = DELETION_RULES[name]
        action = "удалено" if r.action in (DELETE, PERSON) else "обезличено"
        if r.action == KEEP_FINANCE:
            action = "запись сохранена, свободный текст стерт"
        categories.append({"table": name, "group": r.group, "what": r.what, "action": action, "rows": n})
    act = {"schema": 2, "kind": "deletion_act", "request_id": str(request_id), "client_ref": client_ref,
           "operator": OPERATOR, "system": SYSTEM, "subject": subject,
           "submitted_at": _iso(req.created_at), "approved_at": _iso(req.decided_at), "executed_at": _iso(at),
           "timing": timing, "executor": "оператор платформы командой client_delete по разрешению владельца",
           "categories": categories, "people": {"delete": len(ppl.delete), "membership_only": ppl.membership_only},
           # число строк только у денег клиента: журнал платформы и выписки целиком по клиенту не считаются
           "kept": [{"table": name, "what": k.what, "why": k.why,
                     "rows": now_counts["tables"].get(name) if name.startswith("finance.") else None}
                    for name, k in REMAINS.items()],
           "revoked_at": _iso(req.revoked_at), "revoke": req.revoke_state,
           "journal": events + [{"source": "platform_audit_log", "action": "deletion.executed", "at": _iso(at),
                                 "role": "system"}]}
    try:
        sealed = seal_act(act, recipient, acts_dir)
    except Exception:
        db.rollback()
        raise
    # Ошибка здесь не значит, что удаления не было: связь могла пропасть уже после фиксации в базе. Поэтому акт
    # во временных файлах остается; было ли удаление, показывает verify
    db.commit()
    files = []
    for tmp, final in sealed:
        os.replace(tmp, final)
        data = final.read_bytes()
        files.append({"name": final.name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    return {"request_id": str(request_id), "executed_at": _iso(at), "tables": done, "files": files,
            "residual": residual(db, cid), "timing": timing}


def revoke(db: Session, client_ref: str, gw: Gateways | None = None, at: datetime | None = None) -> dict:
    """Шаг 1 раздела 5.2: отзыв внешних доступов, если одобрение было при выключенном флаге. До сухого прогона:
    отзыв пишет журнал клиента и отвязывает чаты, после него план другой."""
    if not execution_enabled():
        raise DeleteError("disabled", "исполнение выключено (%s не 1): нужно слово владельца на эту заявку" % FLAG_ENV)
    req = approved_request(db, client_ref)
    request_id = req.id
    db.rollback()
    return revoke_all(db, request_id, gw, at=at)


def residual(db: Session, client_id) -> dict:
    """Строки клиента, оставшиеся после исполнения в таблицах с правилом delete (должно быть пусто).
    Проверка по client_id заглушки: проверка «нет client_ref в базе» неверна, id заглушки равен client_ref."""
    out = {}
    for name in DELETE_ORDER:
        n = db.scalar(select(func.count()).select_from(_table(name)).where(_project_rows(name, client_id)))
        if n:
            out[name] = n
    counts = finance_db.client_deletion_counts(db, client_id)
    out.update({name: counts[name] for name in FINANCE_DELETE if counts[name]})
    db.rollback()
    return out


def verify(db: Session, client_ref: str) -> dict:
    """После исполнения: заглушка на месте, заявка done, строк клиента в таблицах delete нет, акт под своим именем."""
    try:
        cid = uuid.UUID(client_ref)
    except ValueError:
        raise DeleteError("bad_ref", "client_ref не id клиента") from None
    client = db.get(Client, cid)
    done = db.scalars(select(DeletionRequest).where(
        DeletionRequest.client_ref == client_ref, DeletionRequest.status == "done")).all()
    acts_dir = Path(os.getenv(ACTS_DIR_ENV, DEFAULT_ACTS_DIR))
    act = bool(done) and all([finish_act(req, acts_dir) for req in done])
    out = {"stub": bool(client is not None and client.status == "deleted" and client.slug.startswith(STUB_PREFIX)),
           "done_requests": len(done), "act": act, "residual": residual(db, cid)}
    out["ok"] = out["stub"] and act and not out["residual"]
    return out


def waiting(db: Session) -> dict:
    """Одобренные заявки, которые еще не исполнены: с этого оператор начинает, id клиента и номер ему взять негде.
    Без имен и адресов: какой это проект, видно в админке по id."""
    rows = db.scalars(select(DeletionRequest).where(DeletionRequest.status == "approved")
                      .order_by(DeletionRequest.created_at, DeletionRequest.id)).all()
    return {"requests": [{"client_ref": r.client_ref, "request_id": str(r.id), "from": _iso(window(r)[0]),
                          "to": _iso(window(r)[1]), "revoked": not needs_retry(r)} for r in rows]}


# ------------------------------------------------------------------ командная строка


def _print(kind: str, data: dict) -> None:
    print("%s: %s" % (kind, json.dumps(data, ensure_ascii=False, sort_keys=True)))
    print(brief(kind, data))


def brief(kind: str, data: dict) -> str:
    """Строка для публичного журнала Actions (echo-ctl client-delete): номер заявки, даты и коды, без чисел строк по
    таблицам. Полный ответ остается в журнале сервера."""
    if kind == "list":  # первые десять, самые старые: всего видно в approved
        return " ".join(["итог: list approved=%d" % len(data["requests"])] + ["r=%s:%s:%s:%s" % (
            r["client_ref"], r["request_id"], r["from"][:10], r["to"][:10]) for r in data["requests"][:10]])
    if kind == "revoke":
        out: dict = {k: v if isinstance(v, str) else ",".join("%s:%s" % kv for kv in v.items())
                     for k, v in data.items()}
    elif kind == "dry-run":
        out = {"request": data["request_id"], "from": data["window"]["start"], "to": data["window"]["last_day"],
               "revoked": "yes" if data["revoked"] else "no", "live_access": ",".join(data["live_access"]) or "none",
               "accounts": data["counts"]["people"]["delete"], "rows": sum(data["counts"]["tables"].values())}
    elif kind == "apply":
        out = {"request": data["request_id"], "at": data["executed_at"], "act_files": len(data["files"]),
               "residual": len(data["residual"])}
    else:
        out = {"ok": "yes" if data["ok"] else "no", "stub": "yes" if data["stub"] else "no",
               "act": "yes" if data["act"] else "no", "residual": len(data["residual"])}
    return "итог: %s %s" % (kind, " ".join("%s=%s" % kv for kv in out.items()))


# ошибка базы не говорит, успела ли фиксация: apply и revoke не обещают, что изменений нет
AFTER_DB_ERROR = {
    "list": "в базе ничего не изменено",
    "dry-run": "в базе ничего не изменено",
    "verify": "в базе ничего не изменено",
    "revoke": "часть доступов могла быть отозвана: повторите revoke",
    "apply": "исход неизвестен: проверьте командой verify, она же поставит акту его имя",
}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m echo_api.client_delete")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    for name in ("revoke", "dry-run", "apply", "verify"):
        p = sub.add_parser(name)
        p.add_argument("client_ref")
        if name in ("revoke", "apply"):
            p.add_argument("--request", required=True, help="номер заявки из dry-run: id и заявка одного клиента")
        if name == "apply":
            p.add_argument("--backup-at", required=True, help="время проверенной копии базы (ISO 8601 с поясом)")
            p.add_argument("--overdue", action="store_true", help="подтвердить исполнение после 25-го дня")
    args = parser.parse_args(argv)
    from echo_api.database import session_factory

    db = session_factory()()
    try:
        if args.cmd in ("revoke", "apply"):
            found = str(approved_request(db, args.client_ref).id)
            db.rollback()
            if args.request != found:
                raise DeleteError("wrong_request", "номер заявки не тот, что у этого клиента")
        if args.cmd == "list":
            _print("list", waiting(db))
        elif args.cmd == "revoke":
            _print("revoke", revoke(db, args.client_ref))
        elif args.cmd == "dry-run":
            _print("dry-run", dry_run(db, args.client_ref))
        elif args.cmd == "verify":
            result = verify(db, args.client_ref)
            _print("verify", result)
            return 0 if result["ok"] else 1
        else:
            backup_at = datetime.fromisoformat(args.backup_at)
            if backup_at.tzinfo is None:
                raise DeleteError("bad_backup_at", "время копии с часовым поясом")
            result = apply(db, args.client_ref, backup_at=backup_at, overdue=args.overdue)
            _print("apply", result)
            return 1 if result["residual"] else 0
        return 0
    except DeleteError as e:
        print("client_delete: отказ %s" % e, file=sys.stderr)
        return 2
    except SQLAlchemyError as e:  # текст ошибки базы содержит параметры запроса, а в них почты людей
        code = getattr(getattr(e, "orig", None), "sqlstate", None)
        print("client_delete: ошибка базы %s %s, %s" % (type(e).__name__, code, AFTER_DB_ERROR[args.cmd]),
              file=sys.stderr)
        return 3
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
