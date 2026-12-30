"""Замер ниши: какие записи открытых каналов набрали заметно больше обычного (Issue #2060, docs/NICHE-REACH.md).

Имена каналов находит помощник очереди веб-поиском, их приносит работа niche-reach.yml (`echo-ctl niche-reach`).
Telegram читаем с открытой страницы `t.me/s/<имя>`, ВКонтакте методом `wall.get` сервисным ключом (vk_reader).
Запись сравниваем с обычной записью того же канала (медиана просмотров): размер канала тогда не важен.
Наружу идут только записи, которые набрали в HIT раз больше и выше: ссылка, дата, числа, первая строка и начало
текста без людей, ников и адресов (labels.py). Просмотры копятся первые дни, записи моложе READY дней не считаем.

Реклама, розыгрыши, репосты, купленные показы и закрепленные записи ВКонтакте набирают по другим причинам: темой они
не становятся.
В базу ничего не пишем, тексты на сервере не остаются. В счетчиках только числа: их печатает публичный журнал.
"""
import json
import re
import signal
import statistics
import sys
import time
import unicodedata
from collections import Counter
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from echo_api import audit_activity, crypto, labels, vk_reader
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
BOUGHT = 15  # в Telegram ленты рекомендаций нет: во столько раз запись поднимают купленные показы, а не тема
TOP_SOURCE, TOP = 6, 40  # записей от канала и от клиента: один удачливый канал не должен занять весь список
TITLE, REST = 160, 240  # знаков первой строки и начала остального текста
SPARE = 100  # столько знаков за обрезом видит поиск людей: на границе остались бы фамилия без имени и часть телефона
EDGE = 5  # слов у края запаса не показываем: он тоже делит имя и телефон, а метки короче имен подтягивают его к показу
TEXT = 5000  # дальше запись не читаем: у ВКонтакте бывает и 16 тысяч знаков
TG_PAGES, VK_PAGES = 6, 2  # на странице Telegram около 20 записей, у ВКонтакте 100
SOURCE_BUDGET, RUN_BUDGET = 40.0, 900.0  # секунд на канал и на запуск
PAUSE = 0.5  # перед каждым запросом: ВКонтакте разрешает три в секунду
SHORT, LONG = 500, 1500
SIGNS = ("question", "number", "short", "long", "list", "photo", "video", "poll")

_PAID = re.compile(r"\berid\b|рекламодател|на правах реклам|#реклама"
                   r"|(?:^|[\n.!|•])[ \t]*реклама[ \t]*(?:[.|:\n]|$)", re.I)
# «выиграть суд», «конкурсный управляющий», «победитель тендера» это темы, а не розыгрыш
_CONTEST = re.compile(r"розыгрыш|разыгр|гивэвей|\bgiveaway\b|\bвыиграй"
                      r"|\b(?:наш|услови|итог|участ|победител|объявля)\w*\s+(?:\w+\s+){0,2}"
                      r"конкурс(?:а|е|у|ы|ом|ов)?\b", re.I)
# разметка ВКонтакте: [id1|Имя], [id1:bp-1_2|Имя] и @id1 (Имя) это страница человека,
# [club1|Название] и [https://a.ru|текст] ссылки
_PERSON = re.compile(r"\[id\d+[^|\[\]\n]{0,60}\|[^\[\]\n]{0,300}\]|[@*]?\bid\d+\b(?:[ \t]*\([^()\n]{1,100}\))?")
_LINKED = re.compile(r"\[[^\[\]|\n]{1,300}\|([^\[\]\n]{0,300})\]")
_ADDRESS = re.compile(r"(?:https?://|www\.)\S+|\S+@\S+|(?<!\w)@\w+(?:\.\w+)*|\b[\w.-]+\.(?:рф|сайт|онлайн|москва)\b\S*"
                      r"|\b[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*\.(?!js\b)[a-z]{2,24}\b\S*", re.I)
_ITEM = re.compile(r"^[ \t]*(?:[-–—•▪◾▫✅✔➡👉🔹🔸📌*]|\d{1,2}[.)])", re.M)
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


@dataclass
class Source:
    status: str  # ok, few, closed, not_group, no_key, no_data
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

class _Page(audit_activity._Feed):
    """Страница t.me/s еще с текстом и вложениями записей."""

    def __init__(self):
        super().__init__()
        self.texts: dict[int, list[str]] = {}
        self.media: dict[int, set[str]] = {}
        self.foreign: set[int] = set()
        self._now: int | None = None  # запись, внутри которой мы сейчас; у служебной None
        self._depth = 0  # вложенность div внутри текста записи
        self._quote = False  # внутри строки записи, на которую отвечают: она с тем же классом, что и текст

    def handle_starttag(self, tag, attrs):
        before = len(self.posts)
        super().handle_starttag(tag, attrs)
        given = dict(attrs)
        classes = (given.get("class") or "").split()
        if "data-post" in given:
            self._now, self._depth, self._quote = self.posts[-1][0] if len(self.posts) > before else None, 0, False
        elif "tgme_widget_message_reply" in classes:
            self._quote = True
        if self._now is None:
            return
        if self._foreign:
            self.foreign.add(self._now)
        self.media.setdefault(self._now, set()).update(_MEDIA[c] for c in classes if c in _MEDIA)
        if self._depth:
            self._depth += tag == "div"
            if tag == "br":
                self.texts[self._now].append("\n")
        elif "tgme_widget_message_text" in classes and not self._quote:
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

    def read(self) -> list[Post]:
        out = []
        for number, day, views in self.posts:
            if day is not None:
                text = "".join(self.texts.get(number, ()))
                out.append(Post(number, day, views, text[:TEXT], frozenset(self.media.get(number, ())),
                                number in self.foreign, bool(_PAID.search(text))))
        return out


def _again(fetch: Callable[[str], str], url: str, until: float) -> str:
    """Страница, если нужно, со второй попытки: один обрыв сети не должен лишать нас целого канала."""
    for _ in range(2):
        if time.monotonic() < until:
            time.sleep(PAUSE)
            with suppress(ProbeError):
                return fetch(url)
    raise ProbeError("no_answer", "страница не прочитана")


def read_telegram(name: str, since: date, fetch: Callable[[str], str], until: float) -> Source:
    posts: dict[int, Post] = {}
    before, asked = None, False
    for _ in range(TG_PAGES):
        page = _Page()
        try:
            page.feed(_again(fetch, "https://%s/s/%s%s" % (HOST, name, "?before=%d" % before if before else ""), until))
        except ProbeError:
            break  # что успели прочитать, то и сравним
        asked = True
        new = [p for p in page.read() if p.id not in posts]
        posts.update((p.id, p) for p in new)
        if not new or not page.lowest or page.lowest <= 1 or min(p.day for p in new) < since:
            break
        before = page.lowest
    if not posts:
        return Source("closed" if asked else "no_data")
    return Source("ok", list(posts.values()), "https://%s/%s/" % (HOST, name))


# ---------- ВКонтакте ----------

def _vk_post(raw: dict) -> Post:
    """Запись стены. Номер или просмотры не числа: ValueError, канал получает no_data, остальные идут дальше."""
    views = (raw.get("views") or {}).get("count")
    if type(raw["id"]) is not int or raw["id"] <= 0 or views is not None and (type(views) is not int or views < 0):
        raise ValueError("странная запись")
    text = str(raw.get("text") or "")
    kinds = {x["type"] for x in raw.get("attachments") or ()}
    return Post(raw["id"], datetime.fromtimestamp(raw["date"], UTC).astimezone(MSK).date(),
                views, text[:TEXT],
                frozenset(kinds & {"photo", "video", "poll"}), bool(raw.get("copy_history")),
                bool(raw.get("marked_as_ads") or _PAID.search(text)))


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
        # закрепленная месяцами висит первой, и ее просмотры с обычными не сравнить
        new = [_vk_post(x) for x in items if not x.get("is_pinned")]
        posts.update((p.id, p) for p in new)
        if len(items) < vk_reader.PAGE or min(p.day for p in new) < since:
            break
    return Source("ok", list(posts.values()), "https://vk.com/wall-%d_" % group["id"])


# ---------- сравнение ----------

def signs(post: Post) -> set[str]:
    """Форма записи: какие первые строки, длина и вложения в нише собирают больше. Самого текста тут нет."""
    text = post.text.strip()
    first, size = text.partition("\n")[0], len(text)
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
    """(обычные просмотры, свои записи без рекламы и розыгрышей, из них залетевшие по убыванию). Записей мало:
    обычные 0."""
    first, last = today - timedelta(days=WINDOW), today - timedelta(days=READY)
    fair = [p for p in posts if p.views is not None and first <= p.day <= last
            and not (p.foreign or p.paid or _CONTEST.search(p.text))]
    if len(fair) < MIN_POSTS:
        return 0, fair, []
    usual = max(statistics.median(p.views or 0 for p in fair), 1)
    hits = [p for p in fair if (p.views or 0) >= max(HIT * usual, MIN_VIEWS)]
    return usual, fair, sorted(hits, key=lambda p: (-(p.views or 0), p.id))


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rpartition(" ")[0].rstrip(" ,.:;–—-") + "…"


def _shown(raw: str, hidden: str, limit: int) -> str:
    """Начало скрытого текста. Текст длиннее запаса: слова у края запаса не показываем."""
    if len(raw) > limit + SPARE:
        hidden = " ".join(hidden.split(" ")[:-EDGE]) + "…"
    return _cut(hidden, limit)


def said(text: str) -> tuple[str, str] | None:
    """Первая строка и начало остального без людей, адресов и ников. None: слов нет или человека скрыть не удалось."""
    clean = _ADDRESS.sub(" ", _LINKED.sub(r"\1", _PERSON.sub(" ", text)))
    clean = labels._NICK.sub(lambda m: " " if re.search(r"[\d_.]", m[0]) else m[0], clean)
    clean = "".join(ch for ch in clean.replace("\t", " ").replace("#", " ")
                    if ch == "\n" or unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co"))
    lines = [x for x in (" ".join(line.split()) for line in clean.splitlines()) if _WORD.search(x)]
    if not lines:
        return None
    first, other = lines[0], " ".join(lines[1:])
    try:  # одним текстом: имя в конце первой строки, а фамилия в начале второй
        hidden = labels.Labels().hide(_cut(first, TITLE + SPARE) + "\n" + _cut(other, REST + SPARE), keep=frozenset())
    except labels.Leak:
        return None
    title, _, rest = hidden.partition("\n")
    title = _shown(first, title, TITLE)
    return (title, _shown(other, rest, REST)) if _WORD.search(title) else None  # строка из одного слова длиннее предела


def client(sources: list[tuple[str, str]], today: date, read: Callable[[str, str, date], Source],
           counts: Counter) -> dict:
    """Замер одного клиента. read читает один канал; его отказ не останавливает остальные."""
    seen: list[dict] = []
    rows: list[dict] = []
    forms: dict[str, dict] = {}
    for platform, name in sources:
        source = read(platform, name, today - timedelta(days=WINDOW))
        usual, fair, hits = compared(source.posts, today)
        bought = {p.id for p in hits if platform == "telegram" and (p.views or 0) > BOUGHT * usual}
        if bought:
            counts["bought"] += len(bought)
            fair, hits = ([p for p in some if p.id not in bought] for some in (fair, hits))
        status = "few" if source.status == "ok" and not usual else source.status
        counts["read_" + status] += 1
        seen.append({"platform": platform, "name": name, "status": status, "posts": len(fair), "median": int(usual),
                     "hits": len(hits)})
        if not usual:
            continue
        form = forms.setdefault(platform, {"posts": 0, "hits": 0, "signs": {k: [0, 0, 0.0, 0.0] for k in SIGNS}})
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
                         "views": p.views, "times": int((p.views or 0) / usual), "title": words[0], "text": words[1]})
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
        try:
            if platform == "telegram":
                return read_telegram(name, since, fetch, until)
            return read_vk(name, since, vk_key, until, transport) if vk_key else Source("no_key")
        except (ArithmeticError, AttributeError, LookupError, OSError, TypeError, ValueError):
            return Source("no_data")  # странный ответ одного канала не останавливает остальных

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
    signal.alarm(int(RUN_BUDGET) + 300)  # разбор текста в бюджет не входит, а замок замера вечно держать нельзя
    sys.exit(main())
