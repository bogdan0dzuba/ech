"""Проверка приема на страницах сайта: группа со ссылками против контрольной группы (Issue #861, docs/PAGE-TRIALS.md).

Зачем. Правка «до и после» ничего не доказывает: Google мог прочитать страницу и без нее. Поэтому непрочитанные
страницы одного сайта делятся жребием на две равные группы: на страницы первой Echo AI ставит внутренние ссылки
(page_edit, согласует их владелец или сотрудник, по одной или списком), вторую до конца проверки не трогаем.
Прием помог, если из первой группы Google прочитал заметно больше страниц, чем из второй за то же время.

Правила записаны до начала и по ходу не меняются:
- пары подобраны заранее (то же состояние у Google и тот же раздел сайта), кто в паре получит ссылку, решает жребий;
- ссылки ставятся до APPLY; наблюдение WATCH идет от последней проверенной ссылки или от конца этого срока;
- итог один раз, по состояниям, которые Google назвал после конца наблюдения, и по всем парам, где известны обе
  страницы, в том числе если ссылку на страницу не поставили: выбрасывать такие значит подгонять группу;
- точный тест Фишера, двусторонний, порог ALPHA. Разницы нет или она мала: «не доказано», а не «не помогает»;
- мало ссылок или известных пар: «нет данных».
Состояния страниц это данные Google: проверки стираются вместе с остальным (page_watch_gate.forget). В журнал и в вывод
службы адреса и итоги не пишутся (решение 110). Сам модуль сайт не меняет и Google не спрашивает."""
import random
from collections import defaultdict
from datetime import datetime, timedelta
from math import comb
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from echo_api.models import PageEdit, PageTrial, PageWatch, PageWatchPage
from echo_api.webmaster_collect import url_key

APPLY = timedelta(days=14)  # срок поставить ссылки
WATCH = timedelta(days=14)  # сколько ждем Google после последней ссылки
LATE = timedelta(days=7)  # сколько после наблюдения ждем свежих ответов Google обо всех страницах
ASKED = timedelta(days=2)  # страницу спросили в последнем проходе (он суточный)
PAIRS_MIN = 10  # меньше пар итога не дают: при 10 разница 5 к 0 еще не случайность (Фишер, 0.033)
PAIRS_START, PAIRS_MAX = 12, 20  # начинаем с запасом: адрес может уйти из карты
LINKED_MIN = 80  # процентов первой группы со ссылкой: меньше, и проверяли бы не ссылки
ALPHA = 0.05
FRESH = timedelta(days=7)  # состояние старше в отбор не идет
UNREAD = ("not_crawled", "blocked")  # не читал или не смог открыть
UNCLEAR = "other"  # Google ответил незнакомым текстом: читал или нет, не знаем
OPEN = ("proposed", "opening", "open")  # правка самой страницы еще может дойти до сайта
OVER = ("rejected", "expired", "rolled_back")  # ссылки нет и не будет
LEFT = ("closed", "failed", "stale")  # то же, если запроса не было: открытый запрос владелец может слить и сам


def fisher(a: int, b: int, n: int) -> float:
    """Двусторонний точный тест Фишера: a и b прочитанных в двух группах по n страниц."""
    k, total = a + b, comb(2 * n, a + b)
    chance = [comb(n, i) * comb(n, k - i) for i in range(max(0, k - n), min(n, k) + 1)]
    seen = comb(n, a) * comb(n, b)
    return sum(c for c in chance if c <= seen) / total


def running(db: Session, client_id, lock: bool = False) -> PageTrial | None:
    q = select(PageTrial).where(PageTrial.client_id == client_id, PageTrial.status == "running")
    return db.scalar(q.with_for_update() if lock else q)


def last_done(db: Session, client_id) -> PageTrial | None:
    return db.scalar(select(PageTrial).where(PageTrial.client_id == client_id, PageTrial.status == "done")
                     .order_by(PageTrial.finished_at.desc()).limit(1))


def arms(trial: PageTrial | None) -> dict:
    """{ключ адреса: "link" или "control"} идущей проверки."""
    return {url_key(p["url"]): p["arm"] for p in trial.pages} if trial is not None else {}


def is_control(db: Session, client_id, url: str) -> bool:
    try:
        key = url_key(url)
    except ValueError:  # адрес прислал человек, и он не разбирается: такой страницы в проверке нет
        return False
    return arms(running(db, client_id)).get(key) == "control"


def _links(db: Session, client_id) -> dict:
    """{ключ адреса, на который ведет или может повести наша ссылка: True проверена на живой странице, False в
    работе, None брошена на открытом запросе или слита с другим текстом}."""
    out: dict[tuple, bool | None] = {}
    for links, status in db.execute(select(PageEdit.links, PageEdit.status).where(
            PageEdit.client_id == client_id, PageEdit.kind == "edit", PageEdit.links.is_not(None),
            PageEdit.status.not_in(OVER), or_(PageEdit.status.not_in(LEFT), PageEdit.pr_number.is_not(None)),
            or_(PageEdit.status != "proposed", PageEdit.expires_at > func.now()))):
        for link in links or ():
            key = url_key(link["url"])
            state = True if status == "verified" else None if status in (*LEFT, "diverged") else False
            out[key] = max((out.get(key), state), key=(None, False, True).index)
    return out


def has_link(db: Session, client_id, url: str) -> bool:
    """На эту страницу уже ведет или вот-вот поведет наша ссылка."""
    return _links(db, client_id).get(url_key(url)) is not None


def candidates(db: Session, client_id, rows: list[dict], at: datetime) -> list[tuple[str, tuple]]:
    """(адрес, признаки пары) страниц очереди «Поставить ссылки», которые можно делить: состояние свежее, решения
    человека, нашей ссылки и незаконченной правки нет. rows: строки очереди без решенных."""
    linked = _links(db, client_id)
    busy = {url_key(u) for u in db.scalars(select(PageEdit.url).where(
        PageEdit.client_id == client_id, PageEdit.status.in_(OPEN)))}
    states = {p.url: p for p in db.scalars(select(PageWatchPage).where(PageWatchPage.client_id == client_id))}
    out = []
    for r in rows:
        key, page = url_key(r["url"]), states.get(r["url"])
        if page is None or page.inspected_at is None or page.inspected_at < at - FRESH:
            continue
        if page.bucket != "not_crawled" or key in linked or key in busy:
            continue
        section = urlsplit(r["url"]).path.strip("/").split("/")[0]
        out.append((r["url"], (page.coverage or "", section)))
    return out


def split(pages: list[tuple[str, tuple]], rng) -> list[dict]:
    """Пары внутри одинаковых признаков и жребий внутри пары."""
    alike = defaultdict(list)
    for url, mark in sorted(pages):
        alike[mark].append(url)
    pairs: list[tuple[str, str]] = []
    for _mark, urls in sorted(alike.items()):
        rng.shuffle(urls)
        pairs.extend(zip(urls[::2], urls[1::2], strict=False))
    rng.shuffle(pairs)
    return [{"url": url, "arm": arm, "pair": n, "read": None}
            for n, pair in enumerate(pairs[:PAIRS_MAX]) for url, arm in zip(pair, ("link", "control"), strict=True)]


def why_not(pages: list[tuple[str, tuple]]) -> str | None:
    """Почему проверку сейчас не начать: в очереди мало похожих друг на друга страниц."""
    marks: dict[tuple, int] = defaultdict(int)
    for _url, mark in pages:
        marks[mark] += 1
    return None if sum(n // 2 for n in marks.values()) >= PAIRS_START else "few_pages"


def begin(db: Session, client_id, rows: list[dict], user_id, at: datetime, rng=None) -> str | None:
    """Начать проверку (без commit). Код отказа или None. Строку page_watch держит вызывающий."""
    if running(db, client_id) is not None:
        return "trial_running"
    pages = candidates(db, client_id, rows, at)
    if why_not(pages) is not None:
        return "few_pages"
    db.add(PageTrial(client_id=client_id, kind="links", status="running", started_by=user_id, started_at=at,
                     apply_until=at + APPLY, pages=split(pages, rng or random.SystemRandom())))
    db.flush()
    return None


def stop(db: Session, client_id, at: datetime) -> bool:
    """Остановить без итога (без commit): контрольные страницы снова свободны."""
    trial = running(db, client_id, lock=True)
    if trial is None:
        return False
    trial.status, trial.finished_at = "stopped", at
    return True


def _linked(db: Session, trial: PageTrial) -> tuple[int, int]:
    """(страниц первой группы с проверенной ссылкой, всего в группе)."""
    links = _links(db, trial.client_id)
    mine = [p for p in trial.pages if p["arm"] == "link"]
    return sum(1 for p in mine if links.get(url_key(p["url"]))), len(mine)


def _finish(trial: PageTrial, at: datetime, result: str, reason: str | None = None) -> None:
    trial.status, trial.result, trial.reason, trial.finished_at = "done", result, reason, at


def step(db: Session, row: PageWatch, at: datetime) -> None:
    """Продвинуть идущую проверку после суточного прохода (без commit; строку page_watch держит вызывающий)."""
    trial = running(db, row.client_id, lock=True)
    if trial is None:
        return
    done, total = _linked(db, trial)
    enough = done * 100 >= LINKED_MIN * total
    if trial.check_from is None:
        if done < total and at < trial.apply_until:
            return
        if not enough:
            return _finish(trial, at, "no_data", "few_links")
        trial.check_from = at + WATCH
        return
    since = trial.check_from
    if at < since:
        return
    if not enough:  # ссылки сняли во время наблюдения
        return _finish(trial, at, "no_data", "few_links")
    states = {url_key(p.url): p for p in db.scalars(
        select(PageWatchPage).where(PageWatchPage.client_id == row.client_id))}

    def read(url) -> bool | None:
        page = states.get(url_key(url))
        if page is None or page.inspected_at is None or page.inspected_at < since or page.bucket in (None, UNCLEAR):
            return None
        return page.bucket not in UNREAD

    pages = [dict(p, read=read(p["url"])) for p in trial.pages]
    if any(p["read"] is None for p in pages):
        # доступ к Google временно пропадал или проход оборвался: молчание сервиса это не ответ, ждем прохода до страниц
        mine = [states[k] for k in arms(trial) if k in states]
        if at < since + LATE or any(p.tried_at is None or p.tried_at < at - ASKED for p in mine):
            return
    trial.pages = pages
    link, control = counts(trial)
    if link["pages"] < PAIRS_MIN:
        return _finish(trial, at, "no_data", "few_answers")
    if fisher(link["read"], control["read"], link["pages"]) >= ALPHA:
        return _finish(trial, at, "not_proven")
    _finish(trial, at, "helped" if link["read"] > control["read"] else "worse")


def counts(trial: PageTrial) -> tuple[dict, dict]:
    """Прочитано и всего в группах по парам, где известны обе страницы."""
    known: dict[int, int] = defaultdict(int)
    for p in trial.pages:
        known[p["pair"]] += p["read"] is not None

    def one(arm: str) -> dict:
        return {"read": sum(1 for p in trial.pages if p["arm"] == arm and known[p["pair"]] == 2 and p["read"]),
                "pages": sum(1 for n in known.values() if n == 2)}

    return one("link"), one("control")


def view(db: Session, client_id, rows: list[dict], at: datetime) -> dict:
    """Блок «Проверка ссылок» ответа GET /api/site/page-watch."""
    trial, last = running(db, client_id), last_done(db, client_id)
    out: dict[str, Any] = {"running": None, "last": None, "can_start": False,
           "watch_days": WATCH.days, "apply_days": APPLY.days}
    if trial is not None:
        done, total = _linked(db, trial)
        links = _links(db, client_id)
        # отдельно от очереди: Google мог прочитать страницу сам, и из очереди она ушла, а ссылка ей все равно нужна
        todo = [p["url"] for p in trial.pages if p["arm"] == "link" and links.get(url_key(p["url"])) is None]
        out["running"] = {"started_at": trial.started_at.isoformat(), "apply_until": trial.apply_until.isoformat(),
                          "check_from": trial.check_from.isoformat() if trial.check_from else None,
                          "linked": done, "pages": total, "todo": todo}
    else:
        out["can_start"] = why_not(candidates(db, client_id, rows, at)) is None
    if last is not None:
        link, control = counts(last)
        out["last"] = {"result": last.result, "reason": last.reason,
                       "finished_at": last.finished_at.isoformat() if last.finished_at else None,
                       "link": link, "control": control}
    return out
