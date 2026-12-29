#!/usr/bin/env python3
"""Данные Яндекса для отчета потенциальному клиенту: заказ и результат в закрытом ech-content (решение 1621).

  sales/<заказ>/order.json   что спросить: домен, регионы, фразы Вордстата, запросы выдачи, вопросы нейросети
  sales/<заказ>/data.json    ответ сервера: частоты, места, ответы; пишется работой sales-data.yml

Номер заказа ГГГГ-ММ-ДД-N, без имени компании: он виден в публичном журнале. Формат и цену проверяет сервер
(api/seo/sales_data.py), здесь только пути, вид ответа и запись. В журнал идут счетчики.

  request --repo R --order N --out F   взять заказ из репозитория
  deliver --repo R --order N --json F  записать результат в main

С --compare (docs/CONTENT-REPO.md, раздел 6в): request добавляет к заказу ключ из YANDEX_AI_API_KEY, deliver пишет compare.json.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wordstat_keys as wk  # noqa: E402

ORDER_RE = re.compile(r"\d{4}-\d{2}-\d{2}-[1-9]\d?")
MAX_ANSWER = 5_000_000
PARTS = {"фразы": "wordstat", "выдача": "serp", "вопросы": "gen"}
COMPARE = {"ответы": "compare"}
MASKED = re.compile(r"(?:ИМЯ|ЛИЧНОЕ)\d")  # метка labels.py вместо человека или контакта (решение 1937)
STATES = ("done", "wait", "sent", "failed", "unparsed", "missing")


def folder(repo: Path, order: str) -> Path:
    path = repo / "sales" / order
    if not ORDER_RE.fullmatch(order) or path.parent.is_symlink() or path.is_symlink() or not path.is_dir():
        raise wk.Refuse("заказа нет в ech-content")
    return path


def refuse_masked(repo: Path, order: str) -> None:
    """В результате люди уже скрыты метками вручную: новый сбор вернул бы их имена и телефоны за границу."""
    for name in ("data.json", "compare.json"):
        path = folder(repo, order) / name
        if not path.is_file() or path.is_symlink():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        try:  # json.dumps мог записать буквы кодами \u0418
            text += json.dumps(json.loads(text), ensure_ascii=False)
        except ValueError:
            pass
        if MASKED.search(text):
            raise wk.Refuse("результат этого заказа уже скрыт метками, повторный сбор закрыт (решение __PR__)")


def request(repo: Path, order: str) -> dict:
    refuse_masked(repo, order)
    path = folder(repo, order) / "order.json"
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 50_000:
        raise wk.Refuse("заказа нет в ech-content")
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        body = None
    if not isinstance(body, dict) or "order" in body:
        raise wk.Refuse("заказ не по формату")
    return dict(body, order=order)


def check(data, order: str, parts=PARTS, extra=()) -> dict:
    """Ответ пришел по каналу: вид проверяется до записи."""
    try:
        ok = set(data) == {"schema", "order", "stop", *parts.values(), *extra} and data["schema"] == 1 and data["order"] == order \
            and all(isinstance(s, str) for s in data["stop"]) \
            and all(isinstance(e["key"], str) and e["state"] in STATES for part in parts.values() for e in data[part])
    except (KeyError, TypeError):
        ok = False
    if not ok:
        raise wk.Refuse("ответ сервера не по формату")
    return data


def counts(data: dict, parts=PARTS) -> str:
    return ", ".join(f"{name} {sum(e['state'] == 'done' for e in data[part])} из {len(data[part])}" for name, part in parts.items())


def deliver(repo: Path, data, order: str, compare=False) -> str:
    parts = COMPARE if compare else PARTS
    text = json.dumps(check(data, order, parts, ("spent", "error") if compare else ()), ensure_ascii=False, indent=1) + "\n"
    for _ in range(3):  # каждая попытка от свежей вершины main, как wordstat_keys.deliver
        wk.git(repo, "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
        wk.git(repo, "checkout", "-q", "-f", "-B", "main", "refs/remotes/origin/main")
        # Заказ могли удалить, пока шел сбор: тогда отказ, а не новая папка.
        path = folder(repo, order) / ("compare.json" if compare else "data.json")
        refuse_masked(repo, order)
        if path.is_symlink():
            raise wk.Refuse("заказ не по формату")
        path.write_text(text, encoding="utf-8")
        wk.git(repo, "add", "--", path.relative_to(repo).as_posix())
        if wk.git(repo, "diff", "--cached", "--quiet", check=False).returncode == 0:
            return "без изменений, " + counts(data, parts)
        wk.git(repo, "commit", "-q", "-m", f"Данные для отчета {order}")
        if wk.git(repo, "push", "-q", "origin", "HEAD:main", check=False).returncode == 0:
            return "записано, " + counts(data, parts)
    raise wk.Refuse("не удалось отправить данные в main")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, file in (("request", "--out"), ("deliver", "--json")):
        p = sub.add_parser(name)
        p.add_argument("--repo", required=True, type=Path)
        p.add_argument("--order", required=True)
        p.add_argument(file, required=True, type=Path, dest="file")
        p.add_argument("--compare", action="store_true")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "request":
            body = request(args.repo, args.order)
            if args.compare:
                key = os.environ.get("YANDEX_AI_API_KEY", "").strip()
                if not key:
                    raise wk.Refuse("секрет YANDEX_AI_API_KEY не задан в окружении production")
                body = {"order": body, "key": key}
            args.file.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
            print("заказ принят")
        else:
            if args.file.stat().st_size > MAX_ANSWER:
                raise wk.Refuse("ответ сервера не по формату")
            try:
                data = json.loads(args.file.read_text(encoding="utf-8"))
            except ValueError:
                raise wk.Refuse("ответ сервера не по формату") from None
            print(deliver(args.repo, data, args.order, args.compare))
            for reason in data["stop"]:
                print(f"::error::Остановка: {reason}")
            return 1 if data["stop"] else 0
    except wk.Refuse as error:
        print(f"::error::{error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
