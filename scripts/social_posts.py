#!/usr/bin/env python3
"""Какие посты для соцсетей написать: задания автору (docs/SOCIAL-POSTS.md, docs/CONTENT-QUEUE-RUN.md, действие posts).

    python3 -E -s <ech>/scripts/social_posts.py open --dir <content/slug> [--today ГГГГ-ММ-ДД]
    python3 -E -s <ech>/scripts/social_posts.py covers --dir <content/slug>          предметы обложек, давно не бывшие первыми
    python3 -E -s <ech>/scripts/social_posts.py cover --dir <content/slug> --post <файл поста> --out <файл.png>

Печатает JSON: на каждую пару «статья и сеть» файл статьи, файл поста, назначенный формат, запасные, длину и sells: продает ли пост услугу. Берутся вышедшие в
main статьи клиента с датой от завтрашнего дня на AHEAD дней вперед, у которых поста этой сети еще нет, и только сети из
строки `channels:` облачного брифа. К странице под отрасль (поле segment) или услуги (docs/STRATEGY.md, разделы 5а и 5б) поста
в сети без рекламы нет: весь ее текст о продаже. У одной статьи в разных сетях форматы различаются. Внутри сети форматы чередуются
поровну, пока сервер не сделал вывода по откликам (первые строки site-pages.tsv, POSTS_MARK): формат с пометкой more
берется с весом 3 (примерно каждый второй пост), less 0,5. Совсем ни один не выпадает: иначе нечем было бы проверить, не изменился ли вывод.
Сам пост пишет автор, проверяет его check_articles.py. Сеть, база и модели не вызываются. Зависимость: snowballstemmer.
"""
import argparse
import datetime as dt
import itertools
import json
import sys
from collections import Counter
from pathlib import Path

import check_articles as ca

NETWORKS = ("tg", "vk")  # сети, куда сервер отправляет пост сам (crosspost.CHANNELS)
# сервер пишет эту строку в site-pages.tsv, когда посты Telegram клиента забирает Дзен (generation_input.LONG_MARK)
LONG_MARK = ca.LONG_MARK
AHEAD = 10  # писать на столько дней вперед: раньше незачем, статья еще может измениться
SOON = 3  # ближайшая статья без поста выходит не позже: пора писать всю пачку сразу, а не по одному посту в день

POSTS_MARK = "# post_formats="  # как app/echo_api/generation_input.FORMATS_MARK (тест сверяет)
WEIGHTS = {"more": 3.0, "less": 0.5}  # без пометки 1
RECENT = 15  # постов сети, по которым считается очередь форматов: новый вывод должен сказаться сразу, а не через полгода


def standings(cdir: Path) -> dict:
    """{(сеть, формат): вес} из отметки сервера. Незнакомое пропускается: сервер может быть новее правил."""
    try:
        lines = (cdir / "site-pages.tsv").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    head = itertools.takewhile(lambda line: line.startswith("#"), lines)  # отметки сервера стоят до первой страницы
    said = next((line[len(POSTS_MARK):] for line in head if line.startswith(POSTS_MARK)), "")
    parts = [tuple(x.strip().split(":")) for x in said.split(",")]
    return {(p[0], p[1]): WEIGHTS[p[2]] for p in parts if len(p) == 3 and p[1] in ca.POST_FORMATS and p[2] in WEIGHTS}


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


def _query(text) -> str:
    return " ".join(text.lower().replace("ё", "е").split()) if isinstance(text, str) else ""


def service_queries(cdir: Path) -> set:
    """Запросы страниц услуг из наборов тем клиента (topics/*.json). Неразборный файл не в счет: о нем скажет check_topic_set."""
    out = set()
    for p in sorted((cdir / "topics").glob("*.json")):
        try:
            topics = json.loads(p.read_text(encoding="utf-8"))["topics"]
            out |= {_query(t.get("query")) for t in topics if t.get("service")}
        except (OSError, ValueError, RecursionError, KeyError, TypeError, AttributeError):
            continue
    return out - {""}


def open_tasks(cdir: Path, today: dt.date, ahead: int = AHEAD) -> list:
    """Задания по порядку выхода статей. Файлы, которые не разобрались, пропускаются: о них скажет check_articles."""
    client = ca.load_client(cdir, [])
    allowed = ca.brief_channels(client.brief_text)
    networks = [n for n in NETWORKS if n in allowed]
    done = {(v.path.parent.parent.name, v.path.stem) for v in client.variants}
    days = {(a.path.parent.name, a.path.stem): _day(a) or dt.date.min for a in client.articles}
    posts = sorted(client.variants, key=lambda v: (days.get((v.path.parent.parent.name, v.path.name.split(".")[0]), dt.date.min), v.rel))
    used = {n: [v.meta.get("format") for v in posts if v.meta.get("channel") == n] for n in networks}
    weight = standings(cdir)
    ready = [(day, a) for a in client.articles if a.meta.get("status") == "published" and (day := _day(a)) is not None
             and today < day <= today + dt.timedelta(days=ahead)]
    long_tg, out = long_telegram(cdir), []
    sells, services = ca.promo_module().SELLS, service_queries(cdir)
    for day, art in sorted(ready, key=lambda x: (x[0], x[1].rel)):
        month, taken = art.path.parent.name, set()
        offer = bool(art.meta.get("segment") or art.meta.get("service")) or _query(art.meta.get("primary_query")) in services
        for net in networks:
            if offer and net not in sells:
                continue
            if (month, f"{art.path.stem}.{net}") in done:
                continue
            # самый недобранный к своему весу формат, одинаковый у двух сетей одной статьи только если других не осталось
            last, ever = Counter(used[net][-RECENT:]), Counter(used[net])
            # а формат, которого давно не было, идет первым при любой отметке: без новых постов вывод не перепроверить
            full = last.total() == RECENT
            order = sorted(ca.POST_FORMATS, key=lambda f: (f in taken, bool(last[f]) or not full,
                                                           (last[f] + 1) / weight.get((net, f), 1), ever[f]))
            taken.add(order[0])
            used[net].append(order[0])
            out.append({"article": f"{month}/{art.path.name}", "file": f"{month}/channels/{art.path.stem}.{net}.md",
                        "date": day.isoformat(), "channel": net, "format": order[0], "what": ca.POST_FORMATS[order[0]],
                        "sells": net in sells,  # рассказать об услуге компании, без призыва
                        "length": list(ca.LONG_POST) if long_tg and net == "tg" else [ca.CHANNEL_MIN, ca.CHANNEL_LIMITS[net]],
                        "spare": order[1:]})
    return out


def cover_choice(cdir: Path) -> dict:
    """{предмет: что нарисовано и для каких тем}: сначала те, которых на обложках клиента не было дольше всего."""
    seen = ca.cover_scenes(ca.load_client(cdir, []))
    last = {scene: i for i, scene in enumerate(seen, 1)}
    known = ca.covers_module().scenes()
    return {scene: known[scene] for scene in sorted(known, key=lambda s: last.get(s, 0))}


def draw_cover(cdir: Path, post: Path) -> bytes:
    """Обложка поста точно такой, какой ее нарисует сервер: посмотреть глазами до слияния."""
    client, covers = ca.load_client(cdir, []), ca.covers_module()
    doc = next((v for v in client.variants if v.path.resolve() == post.resolve()), None)
    art = next((a for a in client.articles if doc and a.path == doc.path.parent.parent / (doc.meta.get("article", "") + ".md")), None)
    cover = covers.read(doc.meta) if doc and art else None
    if cover is None:
        raise ValueError("нет такого поста, его статьи или обложки")
    return covers.render(cover, ca.article_slug(art))


def due(cdir: Path, today: dt.date) -> bool:
    """Пора ли писать: статья без поста выходит в ближайшие SOON дней."""
    return bool(open_tasks(cdir, today, SOON))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=["open", "covers", "cover"])
    ap.add_argument("--dir", required=True, type=Path, help="папка клиента content/<slug>")
    ap.add_argument("--today", type=dt.date.fromisoformat, default=None, help="день отсчета, по умолчанию сегодня по Москве")
    ap.add_argument("--post", type=Path, help="cover: файл поста")
    ap.add_argument("--out", type=Path, help="cover: куда записать PNG")
    args = ap.parse_args(argv)
    if args.dir.is_symlink() or not args.dir.is_dir():
        print("нет папки клиента", file=sys.stderr)
        return 2
    if args.command == "cover":
        if not args.post or not args.out:
            print("cover: нужны --post и --out", file=sys.stderr)
            return 2
        try:
            args.out.write_bytes(draw_cover(args.dir, args.post))
        except (OSError, ValueError) as e:
            print(e, file=sys.stderr)
            return 2
        return 0
    result = cover_choice(args.dir) if args.command == "covers" else open_tasks(args.dir, args.today or moscow_today())
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
