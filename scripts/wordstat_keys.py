#!/usr/bin/env python3
"""Ключи клиента из Яндекс Вордстата: фразы на вход, снимок частот на выход, подбор ключей к теме (Issue #769).

В закрытом репозитории содержимого:
  wordstat-clients.txt                     кому разрешен замер: строка `<slug> once`, `<slug> auto` или `<slug> off`, общая
                                           строка `* auto` для всех остальных клиентов с брифом (docs/CONTENT-REPO.md, 6б)
  content/<slug>/wordstat/seeds.txt        фразы, до 30: по одной на строку, регион строкой `# region=Россия`. Файл это
                                           заказ одного замера; те же фразы снова: строка `# замер=ГГГГ-ММ-ДД`
  content/<slug>/wordstat/<дата>[-N].tsv   снимок: до 300 запросов Яндекса на каждую фразу с числом показов за 30 дней

Действия работы wordstat-keys.yml (журнал публичный: печатаются только счетчики и фиксированные слова):
  request --repo R --out F   собрать запрос серверу по клиентам, чей файл фраз еще не замерен
  deliver --repo R --json F  записать снимки, по коммиту на клиента, и отправить в main
Действия треда (печатают запросы клиента, поэтому только в сессии с закрытым репозиторием):
  mode    --dir content/<slug>              заказывать ли замер перед набором тем: order, fresh (снимок свежий) или no
  check   --dir content/<slug>              проверить seeds.txt до коммита
  top     --dir content/<slug> [--min N]    частые запросы без словоформ и повторов: из них выбирают темы
  related --dir content/<slug> --query Q    запросы, близкие к теме
  site    --dir content/<slug>              запросы, по которым Яндекс уже показывает сайт ниже первой страницы (#679)
"""
from __future__ import annotations

import argparse
import datetime as dt
import functools
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_public_content import PUBLIC_CLIENTS  # noqa: E402

SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
# Без операторов Вордстата и кавычек; плюс и минус в начале слова тоже операторы.
SEED_RE = re.compile(r"(?=.{2,80}\Z)[а-яa-z0-9][а-яa-z0-9.+-]*(?: [а-яa-z0-9][а-яa-z0-9.+-]*)*")
SNAP_RE = re.compile(r"(\d{4}-\d{2}-\d{2})(?:-([1-9]\d{0,3}))?\.tsv")
REGIONS = {"Россия": "225", "Москва": "213", "Москва и область": "1", "Санкт-Петербург": "2",
           "Санкт-Петербург и область": "10174"}  # номера регионов Яндекса; другой регион добавляется сюда
MAX_SEEDS = 30  # на клиента
RUN_SEEDS = 60  # на запуск, как KEYS_MAX_SEEDS в api/seo/integrations_check.py
MAX_WORDS = 7  # длиннее Вордстат не принимает
MAX_FILE = 900_000  # байтов в снимке; что не влезло, отбрасывается с самых редких запросов
KEYS_PER_TOPIC = 8
FRESH_DAYS = 28  # снимок моложе: новый замер не нужен, а клиенту по общей строке и не разрешен
AUTHOR = ("Echo AI wordstat-keys", "wordstat-keys@users.noreply.github.com")


class Refuse(Exception):
    """Отказ с фиксированным текстом: он попадает в публичный журнал, поэтому без имен, путей и фраз."""


def _measurable(cdir: Path) -> bool:
    """Папка клиента, которого берет общая строка: есть непустой бриф, это не ссылка и не публичный каталог."""
    brief = cdir / "brief-public.md"
    return bool(SLUG_RE.fullmatch(cdir.name)) and cdir.name not in PUBLIC_CLIENTS and not cdir.is_symlink() \
        and not brief.is_symlink() and brief.is_file() and brief.stat().st_size > 0


def allowed(repo: Path) -> dict:
    """{slug: режим} из wordstat-clients.txt: once и auto по своей строке, `*` по общей. Нет файла: замер никому не разрешен."""
    path = repo / "wordstat-clients.txt"
    if path.is_symlink() or not path.is_file():
        return {}
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        slug, _, mode = line.strip().partition(" ")
        known = mode == "auto" if slug == "*" else SLUG_RE.fullmatch(slug) and mode in ("once", "auto", "off")
        if not known or slug in out or slug in PUBLIC_CLIENTS:
            raise Refuse("wordstat-clients.txt не по формату")
        out[slug] = mode
    content = repo / "content"
    if out.pop("*", None) and content.is_dir() and not content.is_symlink():
        for cdir in content.iterdir():
            if cdir.name not in out and _measurable(cdir):
                out[cdir.name] = "*"
    return {slug: mode for slug, mode in out.items() if mode != "off"}


def parse_seeds(text: str) -> tuple[str, list[str], list[str]]:
    """(регион, фразы, ошибки). Ошибки с текстом фраз печатает только check в сессии треда."""
    region, seeds, errors = "Россия", [], []
    for n, raw in enumerate(text.splitlines(), 1):
        line = " ".join(raw.split())
        if not line:
            continue
        if line.startswith("#"):
            if line.startswith("# region="):
                region = line.removeprefix("# region=")
            elif not re.fullmatch(r"# замер=\d{4}-\d{2}-\d{2}", line):
                errors.append(f"строка {n}: с решетки только «# region=<регион>» и «# замер=ГГГГ-ММ-ДД»")
            continue
        phrase = line.lower().replace("ё", "е")
        if not SEED_RE.fullmatch(phrase):
            errors.append(f"строка {n}: слова из букв и цифр, внутри слова точка, плюс и дефис, до 80 знаков")
        elif len(phrase.split()) > MAX_WORDS:
            errors.append(f"строка {n}: больше {MAX_WORDS} слов")
        elif re.search(r"\d{6}", phrase):
            errors.append(f"строка {n}: длинное число (телефон или ИНН) в запрос не идет")
        elif phrase in seeds:
            errors.append(f"строка {n}: фраза повторяется")
        else:
            seeds.append(phrase)
    if region not in REGIONS:
        errors.append("регион не из списка: " + ", ".join(REGIONS))
    if not seeds:
        errors.append("нет ни одной фразы")
    if len(seeds) > MAX_SEEDS:
        errors.append(f"фраз больше {MAX_SEEDS}")
    return region, seeds, errors


def snapshots(cdir: Path) -> list[Path]:
    """Снимки клиента от старых к новым."""
    folder = cdir / "wordstat"
    if folder.is_symlink() or not folder.is_dir():
        return []
    found = [(m.group(1), int(m.group(2) or 1), p) for p in folder.iterdir()
             if (m := SNAP_RE.fullmatch(p.name)) and p.is_file() and not p.is_symlink()]
    return [p for _, _, p in sorted(found)]


def read_snapshot(path: Path) -> tuple[dict, list[tuple[str, str, int]]]:
    """(шапка, строки (вид, запрос, число)). Вид: total, top или similar."""
    head, rows = {}, []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("# "):
            key, eq, value = line[2:].partition("=")
            if eq:
                head[key] = value
            continue
        parts = line.split("\t")
        if len(parts) == 3 and parts[2].isdigit():
            rows.append((parts[0], parts[1], int(parts[2])))
    return head, rows


def fresh(cdir: Path, today: dt.date) -> bool:
    """Есть снимок с запросами моложе FRESH_DAYS дней. Пустой снимок не в счет: по нему темы не выбрать."""
    path = last_snapshot(cdir)[0]
    return path is not None and (today - dt.date.fromisoformat(SNAP_RE.fullmatch(path.name).group(1))).days < FRESH_DAYS


def measured_recently(cdir: Path, today: dt.date) -> bool:
    """Замер был меньше FRESH_DAYS дней назад, даже без единого числа: за него уже заплачено."""
    names = [SNAP_RE.fullmatch(p.name).group(1) for p in snapshots(cdir)]
    return bool(names) and (today - dt.date.fromisoformat(names[-1])).days < FRESH_DAYS


def order_mode(cdir: Path, today: dt.date) -> str:
    """Что делать запуску очереди перед набором тем: order (заказать замер), fresh (темы по готовому снимку), no."""
    mode = allowed(cdir.parent.parent).get(cdir.name)
    if mode not in ("auto", "*"):
        return "no"
    if fresh(cdir, today):
        return "fresh"
    return "no" if mode == "*" and measured_recently(cdir, today) else "order"


def _seeds_file(cdir: Path) -> bytes | None:
    path = cdir / "wordstat" / "seeds.txt"
    if cdir.is_symlink() or path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        return None
    data = path.read_bytes()
    if len(data) > 20_000:
        raise Refuse("файл фраз больше предела")
    return data


def build_request(repo: Path, today: dt.date) -> tuple[dict, dict]:
    """Запрос серверу и счетчики. Клиент с ошибкой в файле фраз пропускается, остальных не останавливает. Первыми идут
    клиенты без единого снимка: новому клиенту темы нужнее. Клиент по общей строке платит не чаще раза в FRESH_DAYS дней,
    что бы ни лежало в файле фраз: предел месяца общий, один клиент не должен забрать его у остальных.
    Файл фраз, по которому снимок уже есть, второй раз не оплачивается никогда: иначе `once` стал бы регулярным замером."""
    items, counts = [], {"done": 0, "no_seeds": 0, "bad_seeds": 0, "waiting": 0, "recent": 0}
    left = RUN_SEEDS
    modes = allowed(repo)
    for slug in sorted(modes, key=lambda s: (bool(snapshots(repo / "content" / s)), s)):
        cdir = repo / "content" / slug
        data = _seeds_file(cdir)
        if data is None:
            counts["no_seeds"] += 1
            continue
        try:
            region, seeds, errors = parse_seeds(data.decode("utf-8"))
        except UnicodeDecodeError:
            errors = ["не UTF-8"]
        if errors:
            counts["bad_seeds"] += 1
            continue
        sha = hashlib.sha256(data).hexdigest()
        if any(read_snapshot(p)[0].get("seeds_sha") == sha for p in snapshots(cdir)):
            counts["done"] += 1
            continue
        if modes[slug] == "*" and measured_recently(cdir, today):
            counts["recent"] += 1
            continue
        if len(seeds) > left:
            counts["waiting"] += 1  # следующий запуск: предел фраз на запуск
            continue
        left -= len(seeds)
        items.append({"slug": slug, "region": REGIONS[region], "seeds": seeds})
    return {"schema": 1, "items": items}, counts


def _count(value) -> bool:
    return type(value) is int and 0 <= value < 10**12


def snapshot_text(item: dict, region: str, seeds_sha: str, date: str) -> tuple[str, bool]:
    """(текст снимка, есть ли в нем числа). Один запрос пишется один раз: у первой фразы, где он встретился."""
    lines = ["# wordstat_snapshot=1", f"# checked_at={date}", "# period=30 дней", f"# region={region}",
             f"# seeds_sha={seeds_sha}", "# вид<TAB>запрос<TAB>показов: total это сама фраза, top запросы с ее словами, similar похожие"]
    lines += [f"total\t{a['seed']}\t{a['total']}" for a in item["answers"] if a["total"] is not None]
    left = MAX_FILE - sum(len(x.encode("utf-8")) + 1 for x in lines)
    seen, rows = set(), []
    for a in item["answers"]:
        for kind in ("top", "similar"):
            for phrase, count in a[kind]:
                clean = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", phrase).split())
                if not clean or clean.startswith("#") or len(clean) > 200 or clean in seen or re.search(r"\d{6}", clean):
                    continue
                seen.add(clean)
                rows.append((count, f"{kind}\t{clean}\t{count}"))
    found = bool(rows) or any(a["total"] is not None for a in item["answers"])
    keep = set()
    for i in sorted(range(len(rows)), key=lambda i: -rows[i][0]):
        left -= len(rows[i][1].encode("utf-8")) + 1
        if left < 0:
            break
        keep.add(i)
    return "\n".join(lines + [line for i, (_, line) in enumerate(rows) if i in keep]) + "\n", found


def check_answer(data) -> dict:
    """Ответ сервера пришел по каналу: вид проверяется до записи файлов."""
    try:
        ok = data["schema"] == 1 and set(data) == {"schema", "items", "counts", "stop"} \
            and (data["stop"] is None or isinstance(data["stop"], str)) \
            and all(re.fullmatch(r"[a-z_]{1,40}", k) and _count(v) for k, v in data["counts"].items()) \
            and all(SLUG_RE.fullmatch(i["slug"]) and i["region"] in REGIONS.values() and i["answers"] and all(
                SEED_RE.fullmatch(a["seed"]) and dt.date.fromisoformat(a["date"]) and (a["total"] is None or _count(a["total"]))
                and all(isinstance(p, str) and _count(c) for kind in ("top", "similar") for p, c in a[kind])
                for a in i["answers"]) for i in data["items"])
    except (KeyError, TypeError, ValueError, AttributeError):
        ok = False
    if not ok:
        raise Refuse("ответ сервера не по формату")
    return data


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    ident = ["-c", "user.name=" + AUTHOR[0], "-c", "user.email=" + AUTHOR[1], "-c", "commit.gpgsign=false"]
    p = subprocess.run(["git", "-C", str(repo), *ident, *args], capture_output=True)
    if check and p.returncode != 0:
        raise Refuse("команда git не выполнена")
    return p


def apply(repo: Path, data, today: dt.date) -> dict:
    """Снимки по файлам, один коммит на клиента. Клиент, чьи фразы или разрешение изменились за время замера (changed),
    пропускается: остальным снимки нужны. Снимок без единого числа (empty) пишется пустым: он закрывает файл фраз, иначе
    клиент платил бы и занимал место в каждом запуске."""
    names = {v: k for k, v in REGIONS.items()}
    clients, counts = allowed(repo), {"written": 0, "changed": 0, "empty": 0}
    for item in check_answer(data)["items"]:
        cdir = repo / "content" / item["slug"]
        raw = _seeds_file(cdir) if item["slug"] in clients else None
        region, seeds, _ = parse_seeds(raw.decode("utf-8", "replace")) if raw else ("", [], [])
        if [a["seed"] for a in item["answers"]] != seeds or names[item["region"]] != region:
            counts["changed"] += 1
            continue
        date = min(a["date"] for a in item["answers"])  # самый старый ответ: дата в шапке не обещает лишней свежести
        text, found = snapshot_text(item, region, hashlib.sha256(raw).hexdigest(), date)
        # Имя по дню записи, а не по дате ответов: новый снимок всегда последний по имени.
        names_now = [m for p in snapshots(cdir) if (m := SNAP_RE.fullmatch(p.name)).group(1) == today.isoformat()]
        suffix = f"-{max(int(m.group(2) or 1) for m in names_now) + 1}" if names_now else ""
        path = cdir / "wordstat" / f"{today}{suffix}.tsv"
        with open(path, "x", encoding="utf-8") as f:  # x: по чужой ссылке с этим именем не пишет
            f.write(text)
        git(repo, "add", "--", path.relative_to(repo).as_posix())
        git(repo, "commit", "-q", "-m", f"Вордстат: {item['slug']} {today}")
        counts["written"] += 1
        counts["empty"] += not found
    return counts


def deliver(repo: Path, data, today: dt.date) -> dict:
    """Снимки в main. Каждая попытка строится заново от вершины main: пока шел замер, клиента могли удалить с переписанной
    историей, и перенос прежних коммитов (rebase) вернул бы удаленное."""
    for _ in range(3):
        git(repo, "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
        git(repo, "checkout", "-q", "-f", "-B", "main", "refs/remotes/origin/main")
        counts = apply(repo, data, today)
        if not counts["written"] or git(repo, "push", "-q", "origin", "HEAD:main", check=False).returncode == 0:
            return counts
    raise Refuse("не удалось отправить снимок в main")


@functools.lru_cache(maxsize=None)
def _stems(text: str) -> frozenset:
    import check_articles as ca  # нужен snowballstemmer: в работе wordstat-keys.yml его нет, там эти действия не вызываются
    # люди пишут «контент план» и «контент-план»: это одни слова; «санкт-петербург» остается городом
    return ca.query_stemset(re.sub(r"(?<!санкт)-", " ", text.lower()), {"query": {}})


@functools.lru_cache(maxsize=None)
def _words(text: str) -> tuple:
    """Все слова запроса без окончаний, порядка и дефисов. Предлоги, город и «цена» остаются: с ними это другой запрос и
    другое число. Коммерческие слова отмечены: «купить» и «купе» режутся до одной основы."""
    import check_articles as ca
    tokens = re.findall(r"[a-zа-я0-9+#]+", ca.norm_text(text))
    return tuple(sorted((stem, word in ca.COMMERCIAL_WORDS) for word, stem in zip(tokens, ca.word_stems(tokens))))


def related(query: str, rows: list, limit: int = KEYS_PER_TOPIC, segment: str = "") -> list[tuple[str, int]]:
    """Запросы людей, близкие к теме: общих слов не меньше двух, это большая часть слов запроса и заметная часть темы
    (иначе «сайт» и «Яндекс» роднят разные темы). Сначала больше общих слов, затем частота. Словоформы, города и «цена»
    одного запроса дают одну строку, самую частую. Похожие (similar) не входят, как и в top: на первом живом замере
    22.12.2026 они давали «проверить сайт» и вопросы не по теме.
    segment: отрасль страницы. Запрос без нее берется, только если в нем нет слов сверх темы: иначе автор страницы для
    клиник получал бы запросы магазинов."""
    topic, best = _stems(query), {}
    own = _stems(segment) & topic
    for kind, phrase, count in rows:
        if kind == "similar":
            continue
        stems = _stems(phrase)
        if own and not own <= stems and not stems <= topic:
            continue
        common = len(stems & topic)
        if common < 2 or common / len(stems) < 0.6 or common / len(topic) < 0.4:
            continue
        if stems not in best or count > best[stems][2]:
            best[stems] = (common, phrase, count)
    ranked = sorted(best.values(), key=lambda x: (-x[0], -x[2], x[1]))
    return [(phrase, count) for _, phrase, count in ranked[:limit]]


def top(rows: list, minimum: int, limit: int) -> list[tuple[str, int]]:
    """Частые запросы со словами фраз. Похожие (similar) не входят: на живых ответах 09.12.2026 там почти все постороннее."""
    best = {}
    for kind, phrase, count in rows:
        stems = _stems(phrase)
        if kind != "similar" and stems and count >= minimum and (stems not in best or count > best[stems][1]):
            best[stems] = (phrase, count)
    return sorted(best.values(), key=lambda x: (-x[1], x[0]))[:limit]


def asked(query: str, rows: list) -> int | None:
    """Показы самого частого запроса людей с теми же словами (словоформа, порядок, город и «цена» не важны). None: такого
    запроса в снимке нет. Похожие (similar) не считаются, как в top."""
    stems = _stems(query)
    return max((count for kind, phrase, count in rows if kind != "similar" and stems and _stems(phrase) == stems), default=None)


SITE_FILE = "queries-yandex.tsv"
SITE_MAX_AGE = 45  # дней: старше это уже другой сезон, а не «сайт показывается сейчас»


def site_queries(cdir: Path, today: dt.date) -> tuple[str, str, list[tuple[str, int, str]]]:
    """Запросы, по которым Яндекс уже показывает сайт, но не на первой странице (#679): дата снимка, период и строки (запрос,
    показы, средняя позиция) по убыванию показов. Словоформы сложены в самый частый запрос, позиция взвешена показами.
    Первая страница не печатается: новая статья под такой запрос спорила бы со своей же страницей."""
    path = cdir / SITE_FILE
    if cdir.is_symlink() or path.is_symlink() or not path.is_file():
        raise Refuse("файла запросов Яндекса нет")
    head, groups = {}, {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            key, _, value = line[1:].strip().partition("=")
            head[key] = value
            continue
        query, shows, _clicks, position = line.split("\t")
        g = groups.setdefault(_stems(query) or query, {"rows": [], "pos": 0.0, "known": 0, "first": False})
        g["rows"].append((int(shows), query))
        if position != "нет данных":
            g["pos"] += float(position) * int(shows)
            g["known"] += int(shows)
            g["first"] = g["first"] or float(position) <= 10
    if "withdrawn" in head:
        raise Refuse("запросы Яндекса для этого сайта больше не передаются")
    fetched = head.get("fetched", "")
    if (today - dt.date.fromisoformat(fetched)).days > SITE_MAX_AGE:
        raise Refuse("запросы Яндекса старше %d дней" % SITE_MAX_AGE)
    out = []
    for g in groups.values():
        if not g["first"]:  # хоть одна словоформа на первой странице: страница под тему уже есть
            position = round(g["pos"] / g["known"], 1) if g["known"] else None
            out.append((max(g["rows"])[1], sum(n for n, _ in g["rows"]), "нет данных" if position is None else str(position)))
    return fetched, head.get("period", "нет данных"), sorted(out, key=lambda x: (-x[1], x[0]))


def last_snapshot(cdir: Path) -> tuple[Path | None, dict, list]:
    """Последний снимок клиента, в котором есть запросы: файл, шапка, строки. Нет такого: пусто."""
    return next(iter(recent_snapshots(cdir)), (None, {}, []))


def recent_snapshots(cdir: Path) -> list[tuple[Path, dict, list]]:
    """Снимки с запросами от новых к старым: последний и те, что старше его меньше чем на FRESH_DAYS дней, того же
    региона. Замер это до 30 фраз: по одному последнему замер отраслей стирал бы числа всех остальных тем (#1879)."""
    out: list = []
    for path in reversed(snapshots(cdir)):
        head, rows = read_snapshot(path)
        day = dt.date.fromisoformat(SNAP_RE.fullmatch(path.name).group(1))
        if out and (newest - day).days >= FRESH_DAYS:
            break
        if rows and (not out or head.get("region") == out[0][1].get("region")):
            newest = newest if out else day
            out.append((path, head, rows))
    return out


def client_rows(cdir: Path) -> tuple[dict, list]:
    """Шапка последнего снимка и запросы всех свежих. Запрос, который есть в новом снимке, из прежнего не берется."""
    found = recent_snapshots(cdir)
    out, seen = [], set()
    for _, _, rows in found:
        out += [r for r in rows if r[1] not in seen]
        seen |= {phrase for kind, phrase, _ in rows if kind != "similar"}  # похожие не читает никто: число они не заменяют
    return found[0][1] if found else {}, out


def demands(cdir: Path, queries: list[str]) -> list[dict | None]:
    """Спрос по каждой теме для карточки (docs/STRATEGY.md, раздел 4). Число берется у запроса, в котором все слова те же, а
    различаются окончания, порядок и дефис. Тема вида «запрос людей: уточнение» получает число запроса до двоеточия, если в
    нем не меньше двух слов. Чей это запрос, видно в поле phrase. Просто близкий запрос числа не дает: тогда None.
    Снимков несколько: число из самого нового, где запрос есть, дата и файл в карточке от него же."""
    best: dict = {}
    for path, head, rows in recent_snapshots(cdir):
        here: dict = {}
        for kind, phrase, count in rows:
            if kind != "similar" and (words := _words(phrase)) and (words not in here or count > here[words]["count"]):
                here[words] = {"count": count, "phrase": phrase}
        checked = head.get("checked_at", "")
        base = {"month": checked[:7], "region": head.get("region"), "checked_at": checked, "source": "wordstat",
                "snapshot": f"content/{cdir.name}/wordstat/{path.name}@sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}"}
        best = {words: {**hit, **base} for words, hit in here.items()} | best
    out = []
    for query in queries:
        lead = _words(query.partition(":")[0])
        out.append(best.get(_words(query)) or (best.get(lead) if len(lead) > 1 else None))
    return out


def topic_keys(cdir: Path, queries: list[tuple[str, str]]) -> list[list[str]]:
    """Близкие запросы людей к каждой теме (запрос, отрасль или пусто) из свежих снимков, без чисел."""
    _, rows = client_rows(cdir)
    return [[phrase for phrase, _ in related(q, rows, segment=s)] if rows else [] for q, s in queries]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("request", "deliver"):
        p = sub.add_parser(name)
        p.add_argument("--repo", required=True, type=Path)
        if name == "request":
            p.add_argument("--out", required=True, type=Path)
        if name == "deliver":
            p.add_argument("--json", required=True, type=Path)
    for name in ("mode", "check", "top", "related", "site"):
        p = sub.add_parser(name)
        p.add_argument("--dir", required=True, type=Path)
        if name == "top":
            p.add_argument("--min", type=int, default=10)
            p.add_argument("--limit", type=int, default=400)
        if name == "related":
            p.add_argument("--query", required=True)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "request":
            body, counts = build_request(args.repo, dt.datetime.now(dt.timezone.utc).date())
            args.out.write_text(json.dumps(body), encoding="utf-8")
            print("клиентов к замеру %d, фраз %d; уже замерены %d, фраз нет %d, фразы с ошибкой %d, ждут запуска %d, "
                  "замерены недавно %d" % (
                len(body["items"]), sum(len(i["seeds"]) for i in body["items"]), counts["done"], counts["no_seeds"],
                counts["bad_seeds"], counts["waiting"], counts["recent"]))
        elif args.cmd == "deliver":
            data = json.loads(args.json.read_text(encoding="utf-8"))
            counts = deliver(args.repo, data, dt.datetime.now(dt.timezone.utc).date())
            print("снимков записано %d, из них без чисел %d; пропущено, фразы изменились %d; сервер: %s" % (
                counts["written"], counts["empty"], counts["changed"],
                ", ".join("%s=%d" % kv for kv in sorted(data["counts"].items()))))
        elif args.cmd == "mode":
            print(order_mode(args.dir, dt.datetime.now(dt.timezone.utc).date()))
        elif args.cmd == "site":
            fetched, period, found = site_queries(args.dir, dt.datetime.now(dt.timezone.utc).date())
            print(f"Яндекс Вебмастер, снимок {fetched}, сайт не на первой странице, период показов {period}")
            print("С Вордстатом (30 дней) сравнивать с поправкой на длину периода. Показы, позиция, запрос:")
            for phrase, shows, position in found:
                print(f"{shows}\t{position}\t{phrase}")
        elif args.cmd == "check":
            data = _seeds_file(args.dir)
            if data is None:
                raise Refuse("нет файла wordstat/seeds.txt")
            region, seeds, errors = parse_seeds(data.decode("utf-8"))
            for e in errors:
                print("ошибка:", e)
            print(f"фраз {len(seeds)}, регион {region}, стоимость до {len(seeds) * 2} копеек")
            return 1 if errors else 0
        else:
            head, rows = client_rows(args.dir)
            if not rows:
                raise Refuse("снимка с запросами нет")
            print(f"Вордстат, {head.get('region')}, 30 дней до {head.get('checked_at')}, показов в месяц:")
            found = top(rows, args.min, args.limit) if args.cmd == "top" else related(args.query, rows)
            for phrase, count in found:
                print(f"{count}\t{phrase}")
        return 0
    except Refuse as exc:
        print("::error::%s" % exc)
        return 1
    except (OSError, ValueError):
        print("::error::ошибка чтения или записи (подробности не печатаются: журнал публичный)")
        return 1


if __name__ == "__main__":
    sys.exit(main())
