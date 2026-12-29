"""Замер ниши: какие записи открытых каналов набрали заметно больше обычного (Issue #2060, docs/NICHE-REACH.md).

Имена каналов находит помощник очереди веб-поиском, их приносит работа niche-reach.yml (`echo-ctl niche-reach`).
Telegram читаем с открытой страницы `t.me/s/<имя>`, ВКонтакте методом `wall.get` сервисным ключом (vk_reader).
Запись сравниваем с обычной записью того же канала (медиана просмотров): размер канала тогда не важен.
Наружу идут только записи, которые набрали в HIT раз больше и выше: ссылка, дата, числа, первая строка и начало
текста без людей, ников и адресов (labels.py). Просмотры копятся первые дни, записи моложе READY дней не считаем.

Реклама, розыгрыши, чужие и закрепленные записи набирают по другим причинам: темой они не становятся.
В базу ничего не пишем, тексты на сервере не остаются. В счетчиках только числа: их печатает публичный журнал.
"""
import json
import re
import statistics
import sys
import time
import unicodedata
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from echo_api import audit_activity, crypto, labels, post_results, vk_reader
from echo_api.audit_activity import HOST, MSK
from echo_api.site_probe import ProbeError

SCHEMA = 1
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
# у ВКонтакте id123 это страница человека: ее не читаем
NAMES = {"telegram": re.compile(r"[a-z][a-z0-9_]{3,31}"), "vk": re.compile(r"(?!id\d+\Z)[a-z0-9_.]{2,32}")}
RUN_SOURCES = 60  # каналов за запуск, как в scripts/niche_reach.py
WINDOW, READY = 90, 2  # дней: старше не показывает, что смотрят сейчас; моложе просмотры еще копятся
MIN_POSTS = 10  # по меньшему числу записей обычную не узнать
HIT, MIN_VIEWS = 2, 500  # в крошечном канале и десятикратный рост ни о чем не говорит
TOP_SOURCE, TOP = 6, 40  # записей от канала и от клиента: один удачливый канал не должен занять весь список
TITLE, REST = 160, 240  # знаков первой строки и начала остального текста
TG_PAGES, VK_PAGES = 6, 2  # на странице Telegram около 20 записей, у ВКонтакте 100
SOURCE_BUDGET, RUN_BUDGET = 40.0, 900.0  # секунд на канал и на запуск
PAUSE = 0.5  # перед каждым запросом: ВКонтакте разрешает три в секунду
SHORT, LONG = 500, 1500
SIGNS = ("question", "number", "short", "long", "list", "photo", "video", "poll")

_PAID = re.compile(r"\berid\b|рекламодател|на правах реклам|#реклама|(?:^|[\n.!|•])\s*реклама\s*(?:[.|:\n]|$)", re.I)
_CONTEST = re.compile(r"розыгрыш|разыгр|конкурс|гивэвей|\bgiveaway\b|выигра(?:й|ть|ет)|победител[ья]", re.I)
_ADDRESS = re.compile(r"(?:https?://|www\.)\S+|\b[\w.-]+\.(?:ru|com|me|org|net|io|рф|pro|online)\b\S*"
                      r"|\S+@\S+|(?<!\w)@\w+", re.I)
_ITEM = re.compile(r"^\s*(?:[-–—•▪◾▫✅✔➡👉🔹🔸📌*]|\d{1,2}[.)])", re.M)
_WORD = re.compile(r"[а-яёa-z]{3}", re.I)
_MEDIA = {"tgme_widget_message_photo_wrap": "photo", "tgme_widget_message_video_player": "video",
          "tgme_widget_message_roundvideo_player": "video", "tgme_widget_message_poll": "poll"}


class RequestError(ValueError):
    pass


@dataclass(frozen=True)
class Post:
    id: int
    day: date
    views: int | None
    text: str
    media: frozenset = frozenset()
    foreign: bool = False  # репост: просмотры и тема не этого канала
    paid: bool = False
    reactions: int | None = None
    comments: int | None = None
    reposts: int | None = None


@dataclass
class Source:
    status: str  # ok, few, closed, not_group, no_key, no_data
    members: int | None = None
    posts: list[Post] = field(default_factory=list)
    link: str = ""  # начало адреса записи, дальше ее номер


def parse(text: str) -> list[tuple[str, list[tuple[str, str]]]]:
    """[(клиент, [(площадка, имя)])]. Любая странность отвергает весь запрос: файл с именами писала модель."""
    try:
        body = json.loads(text)
        if set(body) != {"schema", "items"} or body["schema"] != SCHEMA:
            raise RequestError("схема")
        out = []
        for item in body["items"]:
            sources = [(platform, name) for platform, name in item["sources"]]
            good = all(p in NAMES and NAMES[p].fullmatch(n) for p, n in sources) and len(set(sources)) == len(sources)
            if set(item) != {"slug", "sources"} or not SLUG_RE.fullmatch(item["slug"]) or not sources or not good:
                raise RequestError("клиент или канал")
            out.append((item["slug"], sources))
    except RequestError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        raise RequestError("вид") from None
    if len({slug for slug, _ in out}) != len(out) or sum(len(sources) for _, sources in out) > RUN_SOURCES:
        raise RequestError("повтор или предел")
    return out


# ---------- Telegram ----------

class _Page(post_results._Feed):
    """Страница t.me/s еще с текстом, вложениями и числом подписчиков."""

    def __init__(self):
        super().__init__()
        self.texts: dict[int, list[str]] = {}
        self.media: dict[int, set[str]] = {}
        self.foreign: set[int] = set()
        self.members: int | None = None
        self._now: int | None = None  # запись, внутри которой мы сейчас; у служебной None
        self._depth = 0  # вложенность div внутри текста записи
        self._quote = False  # внутри строки записи, на которую отвечают: она с тем же классом, что и текст
        self._counter: int | None = None
        self._span = ""

    def handle_starttag(self, tag, attrs):
        before = len(self.posts)
        super().handle_starttag(tag, attrs)
        a = {k: v or "" for k, v in attrs}
        classes = a.get("class", "").split()
        if "data-post" in a:
            self._now, self._depth, self._quote = self.posts[-1][0] if len(self.posts) > before else None, 0, False
        elif tag == "a" and "tgme_widget_message_reply" in classes:
            self._quote = True
        self._span = next((c for c in classes if c in ("counter_value", "counter_type")), "")
        if self._now is None:
            return
        if self._foreign:
            self.foreign.add(self._now)
        self.media.setdefault(self._now, set()).update(_MEDIA[c] for c in classes if c in _MEDIA)
        if self._depth:
            self._depth += tag == "div"
            if tag == "br":
                self.texts[self._now].append("\n")
        elif tag == "div" and "tgme_widget_message_text" in classes and not self._quote:
            self._depth = 1
            self.texts.setdefault(self._now, [])

    def handle_endtag(self, tag):
        if self._depth and tag == "div":
            self._depth -= 1
        self._quote = self._quote and tag != "a"

    def handle_data(self, data):
        super().handle_data(data)
        if self._depth and self._now is not None:
            self.texts[self._now].append(data)
        elif self._span == "counter_value":
            found = audit_activity._VIEWS.fullmatch(data.strip())
            scale = {"": 1, "K": 1000, "M": 1_000_000}
            self._counter = int(float(found[1]) * scale[found[2].upper()]) if found else None
        elif self._span == "counter_type" and data.strip().startswith("subscriber"):
            self.members = self._counter
        self._span = ""

    def read(self) -> list[Post]:
        out = []
        for number, day, views in self.posts:
            if day is not None:
                text = "".join(self.texts.get(number, ()))
                out.append(Post(number, day, views, text, frozenset(self.media.get(number, ())), number in self.foreign,
                                bool(_PAID.search(text)), self.reactions.get(number)))
        return out


def _again(fetch: Callable[[str], str], url: str, until: float) -> str:
    """Страница, если нужно, со второй попытки: один обрыв сети не должен лишать нас целого канала."""
    for last in (False, True):
        if time.monotonic() >= until:
            break
        time.sleep(PAUSE)
        try:
            return fetch(url)
        except ProbeError:
            if last:
                raise
    raise ProbeError("timeout", "время замера вышло")


def read_telegram(name: str, since: date, fetch: Callable[[str], str], until: float) -> Source:
    posts: dict[int, Post] = {}
    members, before, asked = None, None, False
    for _ in range(TG_PAGES):
        page = _Page()
        try:
            page.feed(_again(fetch, "https://%s/s/%s%s" % (HOST, name, "?before=%d" % before if before else ""), until))
        except ProbeError:
            break  # что успели прочитать, то и сравним
        asked, members = True, members or page.members
        new = [p for p in page.read() if p.id not in posts]
        posts.update((p.id, p) for p in new)
        if not new or not page.lowest or page.lowest <= 1 or min(p.day for p in new) < since:
            break
        before = page.lowest
    if not posts:
        return Source("closed" if asked else "no_data")
    return Source("ok", members, list(posts.values()), "https://%s/%s/" % (HOST, name))


# ---------- ВКонтакте ----------

def _number(raw: dict, name: str) -> int | None:
    value = raw.get(name)
    value = value.get("count") if isinstance(value, dict) else None
    return value if type(value) is int and value >= 0 else None


def _vk_post(raw) -> Post | None:
    """None: ответ без номера и даты или закрепленная запись. Она месяцами висит первой, и ее просмотры не сравнить."""
    if not isinstance(raw, dict) or raw.get("is_pinned") or type(raw.get("id")) is not int \
            or type(raw.get("date")) is not int:
        return None
    text = raw.get("text") if isinstance(raw.get("text"), str) else ""
    kinds = {x.get("type") for x in raw.get("attachments") or () if isinstance(x, dict)}
    return Post(raw["id"], datetime.fromtimestamp(raw["date"], UTC).astimezone(MSK).date(), _number(raw, "views"), text,
                frozenset(kinds & {"photo", "video", "poll"}), bool(raw.get("copy_history")),
                bool(raw.get("marked_as_ads") or _PAID.search(text)),
                _number(raw, "likes"), _number(raw, "comments"), _number(raw, "reposts"))


def read_vk(name: str, since: date, key: str, until: float, transport=None) -> Source:
    status, group = vk_reader.community(key, name, transport, until)
    if status != "ok":
        return Source("closed" if status == "deleted" else status)
    posts: dict[int, Post] = {}
    for page in range(VK_PAGES):
        time.sleep(PAUSE)
        ask = {"owner_id": "-%d" % group["id"], "count": str(vk_reader.PAGE), "offset": str(page * vk_reader.PAGE),
               "filter": "owner"}
        wall, code = vk_reader._call(key, "wall.get", ask, transport, until)
        items = wall.get("items") if isinstance(wall, dict) else None
        if not isinstance(items, list):
            if posts:
                break
            why = "no_key" if code in vk_reader.BAD_KEY else "closed" if code in vk_reader.CLOSED else "no_data"
            return Source(why)
        new = [p for x in items if (p := _vk_post(x))]
        posts.update((p.id, p) for p in new)
        if len(items) < vk_reader.PAGE or not new or min(p.day for p in new) < since:
            break
    members = group.get("members_count")
    return Source("ok", members if type(members) is int else None, list(posts.values()),
                  "https://vk.com/wall-%d_" % group["id"])


# ---------- сравнение ----------

def signs(post: Post) -> set[str]:
    """Форма записи: какие первые строки, длина и вложения в нише собирают больше. Самого текста тут нет."""
    lines = [x for x in post.text.splitlines() if x.strip()]
    first, size = lines[0] if lines else "", len(post.text.strip())
    seen = {"question": "?" in first, "number": re.search(r"\d", first), "short": 0 < size < SHORT,
            "long": size >= LONG, "list": len(_ITEM.findall(post.text)) >= 3,
            **{kind: kind in post.media for kind in ("photo", "video", "poll")}}
    return {k for k, yes in seen.items() if yes}


def _form(form: dict, fair: list[Post], good: set[int]) -> None:
    """Добавляет канал к форме площадки. Ожидаемое число и разброс считаем внутри канала (тест Мантеля и Хензеля):
    иначе привычка одного удачливого канала всегда ставить фото сошла бы за причину просмотров."""
    n, h = len(fair), len(good)
    shapes = [(signs(p), p.id in good) for p in fair]
    form["posts"] += n
    form["hits"] += h
    for sign, row in form["signs"].items():
        have = sum(sign in seen for seen, _ in shapes)
        row[0] += have
        row[1] += sum(sign in seen and hit for seen, hit in shapes)
        row[2] += have * h / n
        row[3] += have * h * (n - have) * (n - h) / (n * n * (n - 1))


def compared(posts: list[Post], today: date) -> tuple[float, list[Post], list[Post]]:
    """(обычные просмотры, записи без рекламы и розыгрышей, из них залетевшие по убыванию). Записей мало: обычные 0."""
    first, last = today - timedelta(days=WINDOW), today - timedelta(days=READY)
    whole = [p for p in posts if p.views is not None and not p.foreign and first <= p.day <= last]
    fair = [p for p in whole if not p.paid and not _CONTEST.search(p.text)]
    if len(whole) < MIN_POSTS:
        return 0, fair, []
    usual = max(statistics.median(p.views or 0 for p in whole), 1)
    hits = [p for p in fair if (p.views or 0) >= max(HIT * usual, MIN_VIEWS)]
    return usual, fair, sorted(hits, key=lambda p: (-(p.views or 0), p.id))


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rpartition(" ")[0].rstrip(" ,.:;–—-") + "…"


def said(text: str) -> tuple[str, str] | None:
    """Первая строка и начало остального без людей, адресов и ников. None: слов нет или человека скрыть не удалось."""
    clean = "".join(ch for ch in _ADDRESS.sub(" ", text).replace("\t", " ").replace("#", " ")
                    if ch == "\n" or unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co"))
    lines = [x for x in (" ".join(line.split()) for line in clean.splitlines()) if _WORD.search(x)]
    if not lines:
        return None
    one = labels.Labels()
    try:
        return (one.hide(_cut(lines[0], TITLE), keep=frozenset()),
                one.hide(_cut(" ".join(lines[1:]), REST), keep=frozenset()))
    except labels.Leak:
        return None


def client(sources: list[tuple[str, str]], today: date, read: Callable[[str, str, date], Source],
           counts: Counter) -> dict:
    """Замер одного клиента. read читает один канал; его отказ не останавливает остальные."""
    seen: list[dict] = []
    rows: list[dict] = []
    forms: dict[str, dict] = {}
    for platform, name in sources:
        source = read(platform, name, today - timedelta(days=WINDOW))
        usual, fair, hits = compared(source.posts, today)
        status = "few" if source.status == "ok" and not usual else source.status
        counts["read_" + status] += 1
        seen.append({"platform": platform, "name": name, "status": status, "members": source.members,
                     "posts": len(fair), "median": int(usual), "hits": len(hits)})
        if not usual:
            continue
        form = forms.setdefault(platform, {"posts": 0, "hits": 0, "signs": {k: [0, 0, 0.0, 0.0] for k in SIGNS}})
        if len(fair) > 1:
            _form(form, fair, {p.id for p in hits})
        shown = 0
        for p in hits:
            if shown == TOP_SOURCE:
                break
            words = said(p.text)
            if words is None:
                counts["without_text"] += 1
                continue
            shown += 1
            rows.append({"url": source.link + str(p.id), "platform": platform, "name": name, "date": p.day.isoformat(),
                         "views": p.views, "times": int((p.views or 0) / usual), "reactions": p.reactions,
                         "comments": p.comments, "reposts": p.reposts, "title": words[0], "text": words[1]})
    for form in forms.values():
        form["signs"] = {k: [a, b, round(c, 2), round(d, 2)] for k, (a, b, c, d) in form["signs"].items()}
    rows.sort(key=lambda r: (-r["times"], -r["views"], r["url"]))
    counts["posts"] += len(rows[:TOP])
    return {"date": today.isoformat(), "sources": seen, "posts": rows[:TOP], "forms": forms}


def _key() -> str | None:
    try:
        return vk_reader._saved_key()
    except crypto.CryptoError:  # ключ не читается: замер выходит по одному Telegram
        return None


def build(items: list, fetch=audit_activity.default_fetch, key: Callable[[], str | None] = _key, transport=None,
          today: date | None = None) -> dict:
    today, stop, vk_key = today or datetime.now(MSK).date(), time.monotonic() + RUN_BUDGET, key()
    counts: Counter = Counter(clients=len(items), sources=sum(len(sources) for _, sources in items))

    def read(platform: str, name: str, since: date) -> Source:
        until = min(stop, time.monotonic() + SOURCE_BUDGET)
        if platform == "telegram":
            return read_telegram(name, since, fetch, until)
        return read_vk(name, since, vk_key, until, transport) if vk_key else Source("no_key")

    out = [{"slug": slug, **client(sources, today, read, counts)} for slug, sources in items]
    return {"schema": SCHEMA, "items": out, "counts": dict(counts)}


def main(argv=None) -> int:
    """python -m echo_api.niche_reach run <файл запроса>: JSON одной строкой. Код 2: аргументы или запрос."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 2 or argv[0] != "run":
        print("использование: python -m echo_api.niche_reach run <файл запроса>", file=sys.stderr)
        return 2
    try:
        with open(argv[1], encoding="utf-8") as f:
            items = parse(f.read())
    except (OSError, UnicodeError, RequestError) as exc:
        print("запрос не принят: %s" % type(exc).__name__, file=sys.stderr)
        return 2
    print(json.dumps(build(items), ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
