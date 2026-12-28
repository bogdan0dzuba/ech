#!/usr/bin/env python3
"""Какие посты для соцсетей написать: задания автору (docs/SOCIAL-POSTS.md, docs/CONTENT-QUEUE-RUN.md, действие posts).

    python3 -E -s <ech>/scripts/social_posts.py open --dir <content/slug> [--today ГГГГ-ММ-ДД]

Печатает JSON: на каждую пару «статья и сеть» файл статьи, файл поста, назначенный формат, запасные и длину. Берутся вышедшие в
main статьи клиента с датой от завтрашнего дня на AHEAD дней вперед, у которых поста этой сети еще нет, и только сети из
строки `channels:` облачного брифа. Форматы чередуются поровну внутри сети, а у одной статьи в разных сетях различаются.
Сам пост пишет автор, проверяет его check_articles.py. Сеть, база и модели не вызываются. Зависимость: snowballstemmer.
"""
import argparse
import datetime as dt
import json
import sys
from collections import Counter
from pathlib import Path

import check_articles as ca

NETWORKS = ("tg", "vk")  # сети, куда сервер отправляет пост сам (crosspost.CHANNELS)
# сервер пишет эту строку в site-pages.tsv, когда посты Telegram клиента забирает Дзен (generation_input.LONG_MARK)
LONG_MARK = "# post_long=tg"
AHEAD = 10  # писать на столько дней вперед: раньше незачем, статья еще может измениться
SOON = 3  # ближайшая статья без поста выходит не позже: пора писать всю пачку сразу, а не по одному посту в день


def moscow_today() -> dt.date:
    return (dt.datetime.now(dt.UTC) + dt.timedelta(hours=3)).date()


def _day(doc) -> dt.date | None:
    try:
        return dt.date.fromisoformat(doc.meta.get("date", ""))
    except ValueError:
        return None


def long_telegram(cdir: Path) -> bool:
    """Пост Telegram нужен развернутый: его же возьмет Дзен."""
    pages = cdir / "site-pages.tsv"
    return pages.is_file() and LONG_MARK in pages.read_text(encoding="utf-8", errors="replace").splitlines()


def open_tasks(cdir: Path, today: dt.date, ahead: int = AHEAD) -> list:
    """Задания по порядку выхода статей. Файлы, которые не разобрались, пропускаются: о них скажет check_articles."""
    client = ca.load_client(cdir, [])
    allowed = ca.brief_channels(client.brief_text)
    networks = [n for n in NETWORKS if n in allowed]
    done = {(v.path.parent.parent.name, v.path.stem) for v in client.variants}
    used = {n: Counter(v.meta.get("format") for v in client.variants if v.meta.get("channel") == n) for n in networks}
    ready = [(day, a) for a in client.articles if a.meta.get("status") == "published" and (day := _day(a)) is not None
             and today < day <= today + dt.timedelta(days=ahead)]
    long_tg, out = long_telegram(cdir), []
    for day, art in sorted(ready, key=lambda x: (x[0], x[1].rel)):
        month, taken = art.path.parent.name, set()
        for net in networks:
            if (month, f"{art.path.stem}.{net}") in done:
                continue
            # реже всего взятый формат, одинаковый у двух сетей одной статьи только если других не осталось
            order = sorted(ca.POST_FORMATS, key=lambda f: (f in taken, used[net][f]))
            taken.add(order[0])
            used[net][order[0]] += 1
            out.append({"article": f"{month}/{art.path.name}", "file": f"{month}/channels/{art.path.stem}.{net}.md",
                        "date": day.isoformat(), "channel": net, "format": order[0], "what": ca.POST_FORMATS[order[0]],
                        "length": list(ca.LONG_POST) if long_tg and net == "tg" else [ca.CHANNEL_MIN, ca.CHANNEL_LIMITS[net]],
                        "spare": order[1:]})
    return out


def due(cdir: Path, today: dt.date) -> bool:
    """Пора ли писать: статья без поста выходит в ближайшие SOON дней."""
    return bool(open_tasks(cdir, today, SOON))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=["open"])
    ap.add_argument("--dir", required=True, type=Path, help="папка клиента content/<slug>")
    ap.add_argument("--today", type=dt.date.fromisoformat, default=None, help="день отсчета, по умолчанию сегодня по Москве")
    args = ap.parse_args(argv)
    if args.dir.is_symlink() or not args.dir.is_dir():
        print("нет папки клиента", file=sys.stderr)
        return 2
    print(json.dumps(open_tasks(args.dir, args.today or moscow_today()), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
