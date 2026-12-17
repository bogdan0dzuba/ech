"""Шаги подготовки стратегии клиента для экрана «Стратегия» админки (PR З2, docs/CLIENT-PIPELINE.md, задача З2).

Один расчет на сервере, без записи в базу: по каждому шагу пути до плана для генерации сказано, готов ли он, кто
сейчас действует (админ, клиент или система), почему шаг не готов и одно действие админа, если оно есть. Шаги идут
по порядку: tariff, brief, site, topics, review, plan, ymyl. Текущий: первый неготовый; остальные неготовые ждут.

Числа Search Console, Метрики и запросы Яндекса в шаги не входят (решение 110): только состояние и причина словами.
"""
from sqlalchemy.orm import Session

from echo_api import brief as brief_mod
from echo_api import generation_input as gen
from echo_api import strategy_service as svc

STEPS = ("tariff", "brief", "site", "topics", "review", "plan", "ymyl")
TITLES = {
    "tariff": "Тариф и объем",
    "brief": "Облачный бриф",
    "site": "Анализ сайта",
    "topics": "Набор тем",
    "review": "Темы «нужна проверка»",
    "plan": "План месяца согласован клиентом",
    "ymyl": "Тематика ymyl тем плана",
}


def _step(key, done, who=None, text="", action=None, at=None) -> dict:
    return {"key": key, "title": TITLES[key], "done": bool(done), "who": None if done else who, "text": text,
            "action": action, "at": at}


def _tariff(view: dict) -> dict:
    source, value, tariff = view["month_articles_source"], view["month_articles"], view["month_tariff"]
    if source == "override":
        return _step("tariff", True, text="Исключение из тарифа: %s статей в месяц." % value, action="month_override")
    if source == "package":
        return _step("tariff", True, text="%s статей в месяц по тарифу «%s»." % (value, tariff["title"]),
                     action="month_override")
    if tariff is not None:
        return _step("tariff", False, "admin", "Тариф «%s» начнется %s: до этого план не строится." % (
            tariff["title"], tariff["started_on"]), "month_override")
    return _step("tariff", False, "admin", "Нет тарифа: план не строится. Тариф назначает раздел «Финансы».",
                 "month_override")


def _brief(db: Session, cid) -> dict:
    state = brief_mod.public_state(db, cid)
    if state["deletion_pending"]:
        return _step("brief", False, "admin", "По клиенту есть заявка на удаление данных: работа остановлена.")
    if len(state["missing"]) == len(brief_mod.REQUIRED):
        return _step("brief", False, "client", "Клиент еще не заполнил анкету о компании.")
    if state["missing"]:
        return _step("brief", False, "client", "В анкете клиента не заполнены обязательные поля.")
    if state["findings"]:
        return _step("brief", False, "admin", "В облачном брифе найдены персональные данные: исправьте бриф.",
                     "open_brief")
    if not state["approved"]:
        return _step("brief", False, "admin", "Анкета заполнена: просмотрите и одобрите облачный бриф.", "open_brief")
    return _step("brief", True, text="Облачный бриф одобрен.", at=state["approved_at"])


def _site(db: Session, cid) -> dict:
    if svc.site_of(db, cid) is None:
        return _step("site", False, "client", "Клиент еще не сохранил адрес сайта.")
    if not gen.site_pages(db, cid):
        return _step("site", False, "system", "Список страниц сайта еще не собран (план оптимизации или чтение карты "
                                              "сайта): без него темы получат «нужна проверка».")
    return _step("site", True, text="Список страниц сайта собран.")


def _topics(view: dict) -> dict:
    ts = view["topic_set"]
    if ts is None:
        return _step("topics", False, "admin", "Набора тем нет: его готовит исполнитель по брифу и страницам сайта.",
                     "topics_input")
    if ts["brief_sha"] != view["brief_sha"]:
        return _step("topics", False, "admin", "Набор тем сделан по прежнему брифу: нужен новый набор.",
                     "topics_input", ts["imported_at"])
    return _step("topics", True, text="Набор тем загружен.", at=ts["imported_at"])


def _review(view: dict) -> dict:
    review = view["review"]
    if review["version"] is None:
        return _step("review", False, "client", "Стратегия еще не собрана: клиент собирает ее в кабинете.")
    left = [t for t in review["topics"] if t["rule_decision"] == "check" and t["review"] is None]
    if left:
        return _step("review", False, "admin", "Тем без решения: %d. Решите по каждой ниже." % len(left), "review")
    if review["stale"]:
        return _step("review", False, "client", "Версия стратегии устарела: клиенту нужно собрать ее заново.")
    return _step("review", True, text="По всем темам «нужна проверка» есть решение.")


PLAN_REASONS = {
    "no_site": ("client", "Клиент еще не сохранил адрес сайта."),
    "not_approved": ("client", "Ждет согласования плана клиентом в кабинете."),
    "site_changed": ("client", "План устарел: после согласования сменился адрес сайта. Клиенту нужно согласовать новый."),
    "brief_changed": ("client", "План устарел: после согласования изменился облачный бриф. Клиенту нужно согласовать "
                                "новый."),
}


def build(db: Session, cid, view: dict) -> dict:
    """Шаги и темы плана для ввода ymyl. `view`: ответ экрана без шагов (набор тем, потолок, решения по темам)."""
    plan = svc.approved_plan(db, cid)
    steps = [_tariff(view), _brief(db, cid), _site(db, cid), _topics(view), _review(view)]
    topics = []
    if plan["status"] == "ok":
        steps.append(_step("plan", True, text="План версии %s согласован." % plan["version"], at=plan["approved_at"]))
        # ymyl нужен только темам, которые уходят в генерацию (plan.tsv): обновление своей страницы и тема с уже
        # вышедшей статьей пропускаются выгрузкой, им ymyl не нужен (generation_input.rows_of)
        named = {t["key"]: t.get("ymyl") for t in plan["topics"]}
        rows, _skipped = gen.rows_of(db, cid, plan["topics"])
        topics = [{"key": r["key"], "query": r["primary_query"], "ymyl": named.get(r["key"])} for r in rows]
        left = sum(1 for t in topics if not t["ymyl"])
        if not topics:
            steps.append(_step("ymyl", False, "client", "В плане нет тем для новых статей: обновления страниц и "
                                                        "отклоненные темы в генерацию не идут."))
        elif left:
            steps.append(_step("ymyl", False, "admin", "Тем без ymyl: %d. Назовите по брифу клиента ниже: без этого "
                                                       "план не уходит в генерацию." % left, "ymyl"))
        else:
            steps.append(_step("ymyl", True, text="ymyl назван у всех тем: план готов для генерации."))
    else:
        who, text = PLAN_REASONS.get(plan["reason"], ("client", "Плана нет."))
        steps.append(_step("plan", False, who, text))
        steps.append(_step("ymyl", False, "admin", "После согласования плана."))
    current = next((s["key"] for s in steps if not s["done"]), None)
    for s in steps:
        s["state"] = "done" if s["done"] else "current" if s["key"] == current else "pending"
    return {"steps": steps, "current": current, "plan_topics": topics}
