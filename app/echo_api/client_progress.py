"""«Ход работы» клиента для команды: что сделано на пути от регистрации до вышедших статей и что мешает дальше
(поручение владельца 18.12, направление 6; карточка админки «Клиенты» и строка `cycle` в `echo-ctl numbers`).

Своих состояний модуль не заводит: он только сводит в один перечень то, что уже считают другие модули.
- сайт, Яндекс и данные: `client_stage` (этап аналитики и состояние Метрики и Вебмастера, решение 926);
- изучение сайта, сведения о компании, пакет, стратегия, план и передача в подготовку статей: `strategy_steps`
  (экран «Стратегия», PR #833), тот же расчет, что видит админ на экране «Стратегия»;
- блок канала входа в ech-content: `topics_input.preview` (те же коды, что у `content-input`);
- статьи и публикации: строки `article` и `publication` (канал site), без снятых статей (`withdrawn_at`);
- публикация на сайте: `client_stage.next_publish` (единый статус кабинета клиента, `publish_connection`).

Шаги (`STEPS`) идут по порядку пути, но не строго друг за другом: у каждого перечислены шаги, без которых он не
начинается (`NEEDS`). Шаг: done (сделан), blocked (не сделан, а все нужные ему шаги сделаны: он и мешает дальше), wait
(ждет другого шага). Что мешает (`blockers`) это все blocked шаги: аналитика, стратегия и подключение публикации идут
параллельно (владелец: анализ не ждет блога), поэтому мешать может больше одного шага сразу.
who: client (ждем клиента), team (действие команды Echo AI: админ или исполнитель), system (сделает сервер сам).

Числа Google и запросы Яндекса сюда не входят (решения 110, 153): только состояние и причина словами. Только чтение:
`echo-ctl numbers` считает этот же ход в сессии READ ONLY.
"""
from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import client_stage as stage_mod
from echo_api import strategy_steps
from echo_api import topics_input as tin
from echo_api.models import Article, Client, Connection, Publication, ServicePackage, Site

STEPS = ("site", "yandex", "data", "site_study", "company", "package", "strategy", "plan", "handoff", "articles",
         "publish_channel", "published")
TITLES = {
    "site": "Сайт добавлен",
    "yandex": "Яндекс подключен",
    "data": "Данные получены",
    "site_study": "Сайт изучен",
    "company": "Информация о компании подтверждена",
    "package": "Пакет назначен",
    "strategy": "Стратегия готова",
    "plan": "План месяца согласован",
    "handoff": "План передан в подготовку статей",
    "articles": "Статьи подготовлены",
    "publish_channel": "Публикация на сайт подключена",
    "published": "Статьи выходят на сайте",
}
NEEDS = {
    "site": (),
    "yandex": ("site",),
    "data": ("yandex",),
    "site_study": ("site",),
    "company": (),
    "package": (),
    "strategy": ("company", "site_study"),
    "plan": ("strategy", "package"),
    "handoff": ("plan",),
    "articles": ("handoff",),
    "publish_channel": ("site",),
    "published": ("articles", "publish_channel"),
}
WHO = ("client", "team", "system")
_WHO_OF_STRATEGY = {"admin": "team", "client": "client", "system": "system"}  # strategy_steps говорит «admin»

# Статусы статей и публикаций для счетчиков: закрытые списки из ограничений базы (ck_article_status, PUB_STATUSES)
ARTICLE_STATUSES = ("in_review", "approved", "revision_requested", "rejected")
PUB_STATUSES = ("pending", "publishing", "published", "failed", "unknown", "awaiting")


def _step(key: str, done: bool, code: str, who: str | None = None, text: str = "", at=None) -> dict:
    """code: короткий код причины из закрытого набора исходного модуля (для numbers и для оповещения о застое)."""
    return {"key": key, "title": TITLES[key], "done": bool(done), "code": code, "who": None if done else who,
            "text": text, "at": at}


# --- сайт, Яндекс, данные (client_stage) ---------------------------------------------------------------------------

_YANDEX_TEXT = {
    "connect_yandex": "Клиент не подключил Яндекс: нужен вход через Яндекс ID с доступом к Метрике и Вебмастеру.",
    "fix_metrika": "Подключение Метрики требует действия клиента в «Подключениях».",
    "fix_webmaster": "Подключение Вебмастера требует действия клиента: права на сайт или выбор сайта.",
    "pick_counter": "Клиент не выбрал счетчик Метрики в «Подключениях».",
    "pick_host": "Клиент не выбрал сайт в Вебмастере в «Подключениях».",
}


def _yandex(stage: str, sources: dict) -> dict:
    if stage == "analytics_connected":
        return _step("yandex", True, "ok", text="Счетчик Метрики и сайт Вебмастера выбраны.")
    action = stage_mod.next_action(stage, sources)
    code = action["code"]
    text = _YANDEX_TEXT.get(code, "Подключение Яндекса не закончено.")
    if action.get("reason"):
        code = "%s.%s" % (code, action["reason"])
    return _step("yandex", False, code, "client", text)


def _data(sources: dict) -> dict:
    states = {k: sources[k]["state"] for k in ("metrika", "webmaster")}
    if all(s in ("ok", "stale") for s in states.values()):
        if "stale" in states.values():
            return _step("data", True, "stale", text="Данные Яндекса есть, но давно не обновлялись: проверьте сбор.")
        return _step("data", True, "ok", text="Данные Метрики и Вебмастера идут.")
    waiting = [k for k, s in states.items() if s == "waiting"]
    if waiting:
        return _step("data", False, "waiting_first_data", "system",
                     "Ждем первые данные (%s): сбор идет раз в сутки." % ", ".join(
                         "Метрика" if k == "metrika" else "Вебмастер" for k in waiting))
    return _step("data", False, "source_problem", "client", "У Метрики или Вебмастера нужно действие клиента.")


def _publish_channel(has_site: bool, publish: dict | None) -> dict:
    nxt = stage_mod.next_publish(has_site, publish)
    if nxt["code"] == "none":
        return _step("publish_channel", True, "ok", text="Статьи выходят сами или клиент ставит их сам.")
    text = {
        "publish_unknown": "Состояние публикации не прочиталось: нет данных.",
        "publish_action_required": "Клиент не выбрал, как статьи будут выходить на сайт («Подключение блога»).",
        "publish_developer_pending": "Публикацию подключает помощник клиента (ИИ-агент или разработчик).",
        "publish_team_pending": "Доступ клиент дал, подключение публикации за командой Echo AI.",
        "publish_error": "Доступ к сайту для публикации перестал работать: клиенту нужно обновить доступ.",
    }.get(nxt["code"], "Публикация статей не подключена.")
    code = nxt["code"] + ("." + nxt["reason"] if nxt.get("reason") else "")
    return _step("publish_channel", False, code, nxt["who"], text)


# --- стратегия (strategy_steps) -------------------------------------------------------------------------------------

def _from_strategy(key: str, s: dict, prefix: str = "") -> dict:
    """Шаг «Стратегии» под своим ключом: слова, код и «кто» те же; admin экрана «Стратегия» здесь команда (team)."""
    return _step(key, s["done"], prefix + s["code"], _WHO_OF_STRATEGY.get(s["who"] or "", "team"), s["text"],
                 s.get("at"))


def _strategy(steps: dict) -> dict:
    """Стратегия готова: набор тем по действующему брифу загружен и по темам «нужна проверка» есть решение."""
    topics, review = steps["topics"], steps["review"]
    if not topics["done"]:
        return _from_strategy("strategy", topics, "topics_")
    if not review["done"]:
        return _from_strategy("strategy", review, "review_")
    return _step("strategy", True, "ok", text="Набор тем загружен, по темам «нужна проверка» есть решение.",
                 at=topics.get("at"))


# --- статьи и публикации ---------------------------------------------------------------------------------------------

def article_counts(db: Session, client_ids) -> dict:
    """{client_id: {"articles": {статус: число}, "pubs": {статус: число}}} по каналу site, без снятых статей. Пакетно:
    два запроса на любое число клиентов. Нет строк: пустые счетчики (у клиента статей нет, это не «нет данных»)."""
    ids = list(client_ids)
    out = {cid: {"articles": Counter(), "pubs": Counter(), "needs_human": 0} for cid in ids}
    if not ids:
        return out
    for cid, status, n in db.execute(
            select(Article.client_id, Article.status, func.count())
            .where(Article.client_id.in_(ids), Article.withdrawn_at.is_(None))
            .group_by(Article.client_id, Article.status)):
        out[cid]["articles"][status] = n
    for cid, status, human, n in db.execute(
            select(Publication.client_id, Publication.status, Publication.needs_human, func.count())
            .join(Article, Article.id == Publication.article_id)
            .where(Publication.client_id.in_(ids), Publication.channel == "site", Article.withdrawn_at.is_(None))
            .group_by(Publication.client_id, Publication.status, Publication.needs_human)):
        out[cid]["pubs"][status] += n
        if human:
            out[cid]["needs_human"] += n
    return out


def _articles(counts: dict) -> dict:
    a = counts["articles"]
    total = sum(a.values())
    if total == 0:
        return _step("articles", False, "none_yet", "team",
                     "Статей еще нет: их пишут исполнители Echo AI по согласованному плану месяца.")
    if a["in_review"]:
        return _step("articles", True, "waiting_client",
                     text="Подготовлено статей: %d. Ждут согласования клиентом: %d." % (total, a["in_review"]))
    return _step("articles", True, "ok", text="Подготовлено статей: %d." % total)


def _published(counts: dict) -> dict:
    a, p = counts["articles"], counts["pubs"]
    if p["published"]:
        return _step("published", True, "ok", text="Вышло статей на сайте: %d." % p["published"])
    if p["failed"] or p["unknown"] or counts["needs_human"]:
        return _step("published", False, "publish_problem", "team",
                     "Публикация статьи не прошла или ее итог неизвестен: разберите в «Публикациях».")
    if p["awaiting"]:
        return _step("published", False, "waiting_site_merge", "client",
                     "Статья отправлена на сайт клиента и ждет слияния или сборки на его стороне.")
    if p["pending"] or p["publishing"]:
        return _step("published", False, "queued", "system", "Согласованная статья в очереди публикации.")
    if a["approved"]:
        return _step("published", False, "approved_no_publication", "team",
                     "Согласованная статья есть, а публикации по ней нет: проверьте публикатор.")
    if a["in_review"]:
        return _step("published", False, "waiting_client_approval", "client",
                     "Ждем, когда клиент согласует статью в кабинете («Статьи»).")
    if a["revision_requested"]:
        return _step("published", False, "revision_requested", "team", "Клиент вернул статью на доработку.")
    return _step("published", False, "nothing_approved", "team", "Согласованных статей нет.")


# --- сборка -----------------------------------------------------------------------------------------------------------

def _states(steps: list[dict]) -> None:
    done = {s["key"] for s in steps if s["done"]}
    for s in steps:
        if s["done"]:
            s["state"] = "done"
        elif all(n in done for n in NEEDS[s["key"]]):
            s["state"] = "blocked"
        else:
            s["state"] = "wait"
            s["who"] = None  # ждет другого шага: действует не он
            s["after"] = [TITLES[n] for n in NEEDS[s["key"]] if n not in done]


def build(db: Session, client: Client, info: dict | None = None, publish: dict | None = None,
          counts: dict | None = None) -> dict:
    """Ход работы одного клиента. `info`, `publish`, `counts`: уже посчитанное вызывающим (карточка, numbers), чтобы
    не считать дважды; нет: считается здесь. Ответ: steps (по порядку STEPS), blockers (ключи blocked шагов), codes
    (короткие коды для numbers и оповещений), articles и pubs (счетчики по статусам)."""
    cid = client.id
    has_site = db.scalar(select(Site.id).where(Site.client_id == cid)) is not None
    if info is None:
        info = stage_mod.stages(db, [cid])[cid]
    sources = info["sources"]
    has_conn = db.scalar(select(func.count()).select_from(Connection).where(Connection.client_id == cid)) > 0
    stage = stage_mod.stage_of(has_site, has_conn, sources)
    if publish is None and has_site:
        from echo_api import publish_connection as pc  # тяжелый импорт: только когда нужен
        try:
            publish = pc.status(db, cid)
        except Exception:  # noqa: BLE001 - ход работы живет и без статуса публикации: «нет данных»
            db.rollback()
            publish = None
    if counts is None:
        counts = article_counts(db, [cid])[cid]
    view = strategy_steps.screen(db, cid)
    st = {s["key"]: s for s in view["steps"]}

    steps = [
        _step("site", has_site, "ok" if has_site else "no_site", "client",
              "" if has_site else "Клиент еще не сохранил адрес сайта в «Подключениях»."),
        _yandex(stage, sources),
        _data(sources),
        _from_strategy("site_study", st["site"]),
        _from_strategy("company", st["brief"]),
        _from_strategy("package", st["tariff"]),
        _strategy(st),
        _from_strategy("plan", st["plan"]),
        _handoff(db, client, st["ymyl"]),
        _articles(counts),
        _publish_channel(has_site, publish),
        _published(counts),
    ]
    _states(steps)
    blockers = [s["key"] for s in steps if s["state"] == "blocked"]
    return {"steps": steps, "blockers": blockers, "done": sum(1 for s in steps if s["done"]), "total": len(steps),
            "articles": dict(counts["articles"]), "pubs": dict(counts["pubs"]),
            "codes": _codes(db, cid, steps, view, counts)}


def _handoff(db: Session, client: Client, ymyl: dict) -> dict:
    """Передача плана в подготовку статей: ymyl назван у тем плана (strategy_steps) и канал входа в ech-content не
    закрыт для клиента (коды topics_input.preview, те же, что у content-input)."""
    if not ymyl["done"]:
        return _from_strategy("handoff", ymyl)
    blocked = tin.preview(db, client)["blocked"]
    if blocked is not None:
        text = {"public_client": "Собственный клиент Echo AI: план не уходит в генерацию автоматически (#440).",
                "service_hold": "Обслуживание клиента остановлено: план в подготовку статей не идет.",
                "slug_random": "У клиента случайное имя папки: переименуйте клиента вручную, иначе вход не выдается.",
                }.get(blocked["code"], "Канал входа для подготовки статей закрыт: %s." % blocked["code"])
        return _step("handoff", False, "input_" + blocked["code"], "team", text)
    return _step("handoff", True, "ok", text=ymyl["text"])


def _codes(db: Session, cid, steps: list[dict], view: dict, counts: dict) -> dict:
    """Короткие коды для строки `cycle` в numbers: только закрытые наборы и числа, без имен, адресов и текста тем."""
    by = {s["key"]: s for s in steps}
    review = view["review"]
    left = sum(1 for t in review.get("topics") or [] if t["rule_decision"] == "check" and t["review"] is None)
    ymyl_left = sum(1 for t in view.get("plan_topics") or [] if not t["ymyl"])
    ts = view["topic_set"]
    return {
        "blocked": ",".join("%s/%s" % (s["key"], s["who"]) for s in steps if s["state"] == "blocked") or "-",
        "package": package_state(db, cid), "cap": by["package"]["code"], "articles_per_month": view["month_articles"],
        "brief": by["company"]["code"], "pages": by["site_study"]["code"],
        "topics": "none" if ts is None else ("stale" if ts["brief_sha"] != view["brief_sha"] else "loaded"),
        "review_left": left, "plan": by["plan"]["code"], "ymyl_left": ymyl_left, "handoff": by["handoff"]["code"],
        "articles": ",".join("%s:%d" % (k, counts["articles"][k]) for k in ARTICLE_STATUSES if counts["articles"][k])
        or "0",
        "pubs": ",".join("%s:%d" % (k, counts["pubs"][k]) for k in PUB_STATUSES if counts["pubs"][k]) or "0",
    }


def package_state(db: Session, client_id) -> str:
    """none (пакетов не было), active (открыт), ended (все закрыты): для строки cycle, рядом с источником потолка."""
    rows = db.execute(select(ServicePackage.closed_at).where(ServicePackage.client_id == client_id)).all()
    if not rows:
        return "none"
    return "active" if any(r.closed_at is None for r in rows) else "ended"
