"""Шаги подготовки стратегии клиента для экрана «Стратегия» админки (PR #833, docs/CLIENT-PIPELINE.md, задача З2).

Один расчет на сервере, без записи в базу: по каждому шагу пути до плана для генерации сказано, готов ли он, кто
сейчас действует (админ, клиент или система), почему шаг не готов и одно действие админа, если оно есть. Шаги идут
по порядку: tariff, brief, site, topics, review, plan, ymyl. Текущий: первый неготовый; остальные неготовые ждут.

Числа Google в шаги не входят (решение 110), запросы Яндекса тоже (#679, решение 153 предв.): только состояние и
причина словами.
"""
from sqlalchemy.orm import Session

from echo_api import brief as brief_mod
from echo_api import generation_input as gen
from echo_api import strategy_service as svc
from echo_api.models import Client

STEPS = ("tariff", "brief", "site", "topics", "review", "plan", "ymyl")
TITLES = {
    "tariff": "Тариф и объем",
    "brief": "Облачный бриф",
    "site": "Анализ сайта",
    "topics": "Набор тем",
    "review": "Темы «нужна проверка»",
    "plan": "План месяца согласован клиентом",
    "ymyl": "Тематика ymyl и передача в генерацию",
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


def _ymyl(db: Session, cid, plan: dict) -> tuple[dict, list]:
    """Последний шаг: ymyl тем плана и передача в генерацию. Те же проверки, что у выгрузки (generation_input.prepare):
    приостановка обслуживания, клиент Echo AI, имя клиента, темы, которые не уходят в генерацию (приемка PR #833, С1, С3).
    ymyl нужен только темам, которые уходят в генерацию (plan.tsv); обновление страницы и уже написанная тема его не
    требуют. Названный под прежним брифом не действует: он в `ymyl_prev`, человек подтверждает его (С2)."""
    cards = {t["key"]: t for t in plan["topics"]}
    try:
        prep = gen.prepare(db, db.get(Client, cid))
    except gen.GenerationError as exc:
        if exc.code != "no_topics":
            who = "admin"
            text = {"service_hold": "Обслуживание клиента остановлено (приостановка, закрытие, удаление или сайт "
                                    "отключен владельцем): план в генерацию не идет.",
                    "public_client": "Собственный клиент Echo AI: его план пока не выгружается в генерацию (папка в "
                                     "публичном репозитории, #440)."}.get(exc.code, exc.message)
            return _step("ymyl", False, who, text), []
        skipped = exc.extra.get("skipped") or []
        if any(x.get("kind") == "topic_set" for x in skipped):
            return _step("ymyl", False, "admin", "Темы плана отсеяны при подготовке к генерации (похоже на ПДн, "
                                                 "короткий актив или пустой запрос): нужен исправленный набор тем.",
                         "topics_input"), []
        if all(x.get("kind") == "written" for x in skipped):
            return _step("ymyl", True, text="Статьи по темам плана уже есть: новых тем для генерации в этом плане "
                                            "нет."), []
        if any(x.get("kind") == "written" for x in skipped):
            return _step("ymyl", True, text="Новых тем для генерации в этом плане нет: по части тем статьи уже есть, "
                                            "остальное обновления страниц сайта."), []
        return _step("ymyl", True, text="В плане нет тем для новых статей: только обновления страниц сайта."), []
    topics = [{"key": r["key"], "query": r["primary_query"], "ymyl": cards.get(r["key"], {}).get("ymyl"),
               "ymyl_prev": cards.get(r["key"], {}).get("ymyl_prev")} for r in prep["rows"]]
    left = [t for t in topics if not t["ymyl"]]
    # часть тем плана отсеяна выгрузкой (похоже на ПДн, короткий актив, пустой запрос, нет slug): молча готов шаг не
    # бывает, согласованная тема иначе не будет написана и никто об этом не узнает (приемка PR #833, С4)
    dropped = sum(1 for x in prep["skipped"] if x.get("kind") == "topic_set")
    note = ("Отсеяно %d из %d тем плана (похоже на ПДн, короткий актив, пустой запрос или нет slug; причины в ручной "
            "выгрузке): исправьте набор тем." % (dropped, len(plan["topics"]))) if dropped else ""
    if left:
        prev = sum(1 for t in left if t["ymyl_prev"])
        text = "Тем без ymyl: %d. Назовите по брифу клиента ниже: без этого план не уходит в генерацию." % len(left)
        if prev:
            text += " Из них названо по прежнему брифу и ждет подтверждения: %d." % prev
        return _step("ymyl", False, "admin", (text + " " + note).strip(), "ymyl"), topics
    if dropped:
        return _step("ymyl", False, "admin", "ymyl назван у всех остальных тем. " + note, "topics_input"), topics
    if any(t["ymyl"] != "нет" for t in topics):
        # роль специалиста в брифе проверяют генератор и CI (ymyl-specialist): шаг ее не видит и «готово» не обещает
        return _step("ymyl", True, text="ymyl назван у всех тем. У темы с ymyl не «нет» в брифе клиента нужна строка "
                                        "«Специалист: <роль>», иначе генератор ее пропустит, а CI заблокирует "
                                        "статью."), topics
    return _step("ymyl", True, text="ymyl назван у всех тем."), topics


def build(db: Session, cid, view: dict) -> dict:
    """Шаги и темы плана для ввода ymyl. `view`: ответ экрана без шагов (набор тем, потолок, решения по темам)."""
    plan = svc.approved_plan(db, cid)
    steps = [_tariff(view), _brief(db, cid), _site(db, cid), _topics(view), _review(view)]
    topics = []
    if plan["status"] == "ok":
        steps.append(_step("plan", True, text="План версии %s согласован." % plan["version"], at=plan["approved_at"]))
        last, topics = _ymyl(db, cid, plan)
        steps.append(last)
    else:
        who, text = PLAN_REASONS.get(plan["reason"], ("client", "Плана нет."))
        steps.append(_step("plan", False, who, text))
        steps.append(_step("ymyl", False, "admin", "После согласования плана."))
    current = next((s["key"] for s in steps if not s["done"]), None)
    for s in steps:
        s["state"] = "done" if s["done"] else "current" if s["key"] == current else "pending"
    return {"steps": steps, "current": current, "plan_topics": topics}
