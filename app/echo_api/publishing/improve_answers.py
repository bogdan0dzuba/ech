"""Новые заголовки вышедших страниц из ech-content при доставке (Issue #1605, docs/PAGE-IMPROVE.md, раздел 3).

Задания сервер кладет в `content/<slug>/improve-tasks.json` (content_input), ответы нейросети лежат рядом в
`improve/<ГГГГ-ММ-ДД>[-n].json`: `{"schema": 1, "answers": [{"id", "title", "description", "sensitive"}]}`. Снимок доставки
полный, поэтому старые файлы приходят снова: `page_improve.accept` берет только ответ на открытое задание этого клиента,
остальное ничего не меняет. Каждый ответ проверяет сам сервер (`check_text`).

Статусы отчета: `improve_loaded` (хотя бы один ответ принят или отклонен по тексту), `improve_unchanged` (новых ответов нет),
`improve_skipped` (файл не того вида: клиента это не останавливает, задания снимутся сами через 14 дней), `improve_error`
(сбой базы: следующий запуск повторит, код 1). В отчете только числа и коды.
"""
import json
import os
import re
import stat
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from echo_api import page_improve, service_hold
from echo_api.models import Client

from .importer import HOLD_REASON, FileReport

DIR = "improve"
NAME_RE = re.compile(r"(\d{4}-\d{2}-\d{2})(-[1-9]\d?)?\.json")
MAX_FILE = 256 * 1024
MAX_ANSWERS = 100
FRESH = page_improve.ASK_TTL + timedelta(days=2)  # ответы старше не на что: задание уже снято


def _files(folder: Path, today: date) -> list[str]:
    out = []
    for name in os.listdir(folder):
        m = NAME_RE.fullmatch(name)
        try:
            if m and date.fromisoformat(m.group(1)) >= today - FRESH:
                out.append(name)
        except ValueError:
            continue  # 2026-02-30: такого дня нет
    return sorted(out)


def _answers(path: Path) -> list:
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("not_a_file")
    if info.st_size > MAX_FILE:
        raise ValueError("too_large")
    try:
        body = json.loads(path.read_bytes().decode("utf-8"))
    except (ValueError, RecursionError, OSError):
        raise ValueError("bad_json") from None
    if not isinstance(body, dict) or body.get("schema") != 1 or not isinstance(body.get("answers"), list):
        raise ValueError("bad_schema")
    if len(body["answers"]) > MAX_ANSWERS:
        raise ValueError("too_many")
    return body["answers"]


def import_client_answers(sessions, client_slug: str, client_root: Path, *, today: date | None = None) -> list[FileReport]:
    folder = client_root / DIR
    if folder.is_symlink() or not folder.is_dir():
        return []
    reports = []
    for name in _files(folder, today or datetime.now(UTC).date()):
        rel = "%s/%s" % (DIR, name)
        try:
            answers = _answers(folder / name)
        except ValueError as e:
            reports.append(FileReport(rel, "improve_skipped", str(e)))
            continue
        try:
            with sessions() as db:
                client_id = db.scalar(select(Client.id).where(Client.slug == client_slug))
                if client_id is None:
                    return [FileReport(rel, "improve_skipped", "client_missing")]
                if service_hold.service_hold(db, client_id) is not None:
                    return [FileReport(rel, "improve_skipped", HOLD_REASON)]
                counts = page_improve.accept(db, client_id, answers)
        except Exception as e:  # noqa: BLE001 - текст ошибки может нести данные: только тип
            reports.append(FileReport(rel, "improve_error", type(e).__name__))
            continue
        done = sum(counts.values()) - counts["unknown"]
        reports.append(FileReport(rel, "improve_loaded" if done else "improve_unchanged",
                                  ", ".join("%s %d" % kv for kv in sorted(counts.items())) if done else ""))
    return reports
