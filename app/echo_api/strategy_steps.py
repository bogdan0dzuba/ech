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
from echo_api.service_package import month_cap_view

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


def _step(key, done, who=None, text="", action=None, at=None, code=None) -> dict:
    """code: короткий код состояния шага из закрытого набора (строка cycle в numbers, «Ход работы» карточки клиента);
    слова для человека в text."""
    return {"key": key, "title": TITLES[key], "done": bool(done), "who": None if done else who, "text": text,
            "action": action, "at": at, "code": code or ("ok" if done else "todo")}


def _tariff(view: dict) -> dict:
    source, value, tariff = view["month_articles_source"], view["month_articles"], view["month_tariff"]
    if source == "override":
        return _step("tariff", True, text="Исключение из тарифа: %s статей в месяц." % value, action="month_override",
                     code="override")
    if source == "package":
        return _step("tariff", True, text="%s статей в месяц по тарифу «%s»." % (value, tariff["title"]),
                     action="month_override", code="active")
    if tariff is not None:
        return _step("tariff", False, "admin", "Тариф «%s» начнется %s: до этого план не строится." % (
            tariff["title"], tariff["started_on"]), "month_override", code="future")
    return _step("tariff", False, "admin", "Нет тарифа: план не строится. Тариф назначает раздел «Финансы».",
                 "month_override", code="none")


def _brief(db: Session, cid) -> dict:
    state = brief_mod.public_state(db, cid)
    if state["deletion_pending"]:
        return _step("brief", False, "admin", "По клиенту есть заявка на удаление данных: работа остановлена.",
                     code="deletion")
    if len(state["missing"]) == len(brief_mod.REQUIRED):
        return _step("brief", False, "client", "Клиент еще не заполнил анкету о компании.", code="none")
    if state["missing"]:
        return _step("brief", False, "client", "В анкете клиента не заполнены обязательные поля.", code="incomplete")
    if state["findings"]:
        return _step("brief", False, "admin", "В облачном брифе найдены персональные данные: исправьте бриф.",
                     "open_brief", code="pii")
    if not state["approved"]:
        return _step("brief", False, "client", "Владельцу проекта нужно подтвердить облачный бриф в «О компании» "
                     "(«Что прочтет ИИ-автор»). При прежней анкете это «Бриф о компании». "
                     "Команда также может одобрить бриф в карточке клиента.",
                     code="not_approved")
    return _step("brief", True, text="Облачный бриф одобрен.", at=state["approved_at"], code="approved")


def _site(db: Session, cid) -> dict:
    if svc.site_of(db, cid) is None:
        return _step("site", False, "client", "Клиент еще не сохранил адрес сайта.", code="no_site")
    if not gen.site_pages(db, cid):
        return _step("site", False, "system", "Список страниц сайта еще не собран (план оптимизации или чтение карты "
                                              "сайта): без него темы получат «нужна проверка».", code="no_pages")
    return _step("site", True, text="Список страниц сайта собран.")


def _topics(view: dict) -> dict:
    ts = view["topic_set"]
    if ts is None:
        return _step("topics", False, "admin", "Набора тем нет: его готовит исполнитель по брифу и страницам сайта.",
                     "topics_input", code="none")
    if ts["brief_sha"] != view["brief_sha"]:
        return _step("topics", False, "admin", "Набор тем сделан по прежнему брифу: нужен новый набор.",
                     "topics_input", ts["imported_at"], code="stale")
    return _step("topics", True, text="Набор тем загружен.", at=ts["imported_at"])


def _review(view: dict) -> dict:
    review = view["review"]
    if review["version"] is None:
        return _step("review", False, "client", "Стратегия еще не собрана: клиент собирает ее в кабинете.",
                     code="not_built")
    left = [t for t in review["topics"] if t["rule_decision"] == "check" and t["review"] is None]
    if left:
        return _step("review", False, "admin", "Тем без решения: %d. Решите по каждой ниже." % len(left), "review",
                     code="review_left")
    if review["stale"]:
        return _step("review", False, "client", "Версия стратегии устарела: клиенту нужно собрать ее заново.",
                     code="stale")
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
            return _step("ymyl", False, who, text, code=exc.code), []
        skipped = exc.extra.get("skipped") or []
        if any(x.get("kind") == "topic_set" for x in skipped):
            return _step("ymyl", False, "admin", "Темы плана отсеяны при подготовке к генерации (похоже на ПДн, "
                                                 "короткий актив или пустой запрос): нужен исправленный набор тем.",
                         "topics_input", code="topics_dropped"), []
        if all(x.get("kind") == "written" for x in skipped):
            return _step("ymyl", True, text="Статьи по темам плана уже есть: новых тем для генерации в этом плане "
                                            "нет."), []
        if any(x.get("kind") == "written" for x in skipped):
            return _step("ymyl", True, text="Новых тем для генерации в этом плане нет: по части тем статьи уже есть, "
                                            "остальное обновления страниц сайта."), []
        return _step("ymyl", True, text="В плане нет тем для новых статей: только обновления страниц сайта."), []
    notes = svc.notes_of(db, cid)  # комментарии клиента к темам (миграция 0097): команда видит их рядом с темой
    topics = [{"key": r["key"], "query": r["primary_query"], "ymyl": cards.get(r["key"], {}).get("ymyl"),
               "ymyl_prev": cards.get(r["key"], {}).get("ymyl_prev"),
               "client_note": (notes.get(r["key"]) or {}).get("text")} for r in prep["rows"]]
    left = [t for t in topics if not t["ymyl"]]
    # часть тем плана отсеяна выгрузкой (похоже на ПДн, короткий актив, пустой запрос, нет slug): молча готов шаг не
    # бывает, согласованная тема иначе не будет написана и никто об этом не узнает (приемка PR #833, С4)
    dropped = gen.dropped_topics(prep)
    note = ("Отсеяно %d из %d тем плана (похоже на ПДн, короткий актив, пустой запрос или нет slug; причины в ручной "
            "выгрузке): исправьте набор тем." % (dropped, len(topics) + dropped)) if dropped else ""
    if left:
        prev = sum(1 for t in left if t["ymyl_prev"])
        text = "Тем без ymyl: %d. Назовите по брифу клиента ниже: без этого план не уходит в генерацию." % len(left)
        if prev:
            text += " Из них названо по прежнему брифу и ждет подтверждения: %d." % prev
        return _step("ymyl", False, "admin", (text + " " + note).strip(), "ymyl", code="ymyl_missing"), topics
    if dropped:
        return _step("ymyl", False, "admin", "К передаче автору готова только часть плана. "
                     "Тем с разметкой для выгрузки — %d. " % len(topics) + note, "topics_input",
                     code="topics_dropped"), topics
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
        steps.append(_step("plan", False, who, text, code=plan["reason"] if plan["reason"] in PLAN_REASONS else "none"))
        steps.append(_step("ymyl", False, "admin", "После согласования плана.", code="after_plan"))
    current = next((s["key"] for s in steps if not s["done"]), None)
    for s in steps:
        s["state"] = "done" if s["done"] else "current" if s["key"] == current else "pending"
    return {"steps": steps, "current": current, "plan_topics": topics}


def screen(db: Session, cid) -> dict:
    """Ответ экрана «Стратегия» целиком (GET .../strategy-topics): набор тем, потолок и его источник, бриф, решения по
    темам, шаги и темы плана. Только чтение. Тот же расчет берет «Ход работы» карточки клиента (client_progress), чтобы
    шаги стратегии в двух местах не расходились."""
    out = svc.topic_set_view(db, cid)
    # потолок из тарифа, исключение отдельным полем с причиной (PR #825, З3): стабильный ответ для экрана
    cap = month_cap_view(db, cid)
    out["month_articles"], out["month_articles_source"] = cap["value"], cap["source"]
    out["month_tariff"], out["month_override"] = cap["tariff"], cap["override"]
    out["brief_sha"] = svc.cloud_brief_sha(db, cid)
    out["review"] = svc.review_view(db, cid)
    out.update(build(db, cid, out))  # шаги и темы плана для ymyl (PR #833)
    return out
