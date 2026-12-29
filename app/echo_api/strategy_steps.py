"""Шаги подготовки стратегии клиента для экрана «Стратегия» админки (PR #833, docs/CLIENT-PIPELINE.md, задача З2).

Один расчет на сервере, без записи в базу: по каждому шагу пути до плана для генерации сказано, готов ли он, кто
сейчас действует (админ, клиент или система), почему шаг не готов и одно действие админа, если оно есть. Шаги идут
по порядку: tariff, brief, site, topics, review, plan, ymyl. Текущий: первый неготовый; остальные неготовые ждут.

Числа Google в шаги не входят (решение 110), запросы Яндекса тоже (#679, решение 153 предв.): только состояние и
причина словами.
"""
import logging
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from echo_api import brief as brief_mod
from echo_api import company_profile_service as profile_svc
from echo_api import generation_input as gen
from echo_api import site_plan_service as plan_svc
from echo_api import strategy_next
from echo_api import strategy_service as svc
from echo_api.models import Client, SitePlan
from echo_api.service_package import month_cap_view

log = logging.getLogger("echo_api.strategy_steps")
MSK = ZoneInfo("Europe/Moscow")

STEPS = ("tariff", "brief", "site", "topics", "review", "plan", "ymyl")
TITLES = {
    "tariff": "Тариф и объем",
    "brief": "Сведения о компании",
    "site": "Анализ сайта",
    "topics": "Набор тем",
    "review": "Темы «нужна проверка»",
    "plan": "План месяца согласован",
    "ymyl": "Передача плана в генерацию",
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
    return _step("tariff", False, "admin", "Нет тарифа: план не строится. Назначьте его в «Действиях» карточки клиента.",
                 "month_override", code="none")


_REQUIRED_TEXT = {"company": "чем занимается компания", "services": "услуги", "regions": "регионы"}


def _address_missing(db: Session, cid) -> bool:
    return plan_svc.address_missing(db, db.get(SitePlan, cid), svc.site_of(db, cid))


ASK_ADDRESS = "Попросите клиента проверить адрес: исправляет его в «Подключениях» владелец проекта."


def _draft(db: Session, cid) -> dict | None:
    """Анкета пуста, но сведения уже собраны с сайта (или собираются): человеку остается проверить, а не писать."""
    draft = profile_svc.draft_state(db, cid)
    if draft is None or draft["state"] == "none":
        return None
    if draft["state"] == "ready":
        return _step("brief", False, "client", "Сведения о компании собраны с сайта: проверьте их и нажмите "
                     "«Подтвердить изменения» в «О компании».", code="draft_ready")
    if draft["state"] == "gaps":
        return _step("brief", False, "client", "Сведения о компании собраны с сайта, но на нем не нашлось: %s. "
                     "Дополните и подтвердите в «О компании»." % ", ".join(_REQUIRED_TEXT[f] for f in draft["missing"]),
                     code="draft_gaps")
    if draft["state"] == "pending":
        return _step("brief", False, "system", "Собираем сведения о компании с сайта, обычно это несколько минут.",
                     code="draft_pending")
    if _address_missing(db, cid):
        return _step("brief", False, "client", "Сайт по сохраненному адресу не находится, поэтому сведения о компании с "
                     "него не собраны. " + ASK_ADDRESS, code="draft_unread_address")
    return _step("brief", False, "client", "Сайт не открылся, поэтому сведения о компании с него не собраны. "
                 "Заполните их в «О компании» или проверьте, что сайт открывается.", code="draft_unread")


def _brief(db: Session, cid) -> dict:
    state = brief_mod.public_state(db, cid)
    if state["deletion_pending"]:
        return _step("brief", False, "admin", "По клиенту есть заявка на удаление данных: работа остановлена.",
                     code="deletion")
    draft = _draft(db, cid) if state["missing"] else None
    if draft is not None:
        return draft
    if len(state["missing"]) == len(brief_mod.REQUIRED):
        return _step("brief", False, "client", "Клиент еще не заполнил анкету о компании.", code="none")
    if state["missing"]:
        return _step("brief", False, "client", "В анкете клиента не заполнены обязательные поля.", code="incomplete")
    if state["findings"]:
        return _step("brief", False, "admin", "В сведениях о компании найдены персональные данные: исправьте их.",
                     "open_brief", code="pii")
    if not state["approved"]:
        return _step("brief", False, "client", "Клиенту нужно подтвердить сведения в «О компании». "
                     "Их может одобрить и команда в карточке клиента.",
                     code="not_approved")
    return _step("brief", True, text="Сведения о компании подтверждены.", at=state["approved_at"], code="approved")


def _site_failed(db: Session, cid) -> dict | None:
    """Страниц нет, потому что последняя проверка сайта не удалась: причина ее словами и кто действует. Ждать один сервер
    здесь нельзя: чаще всего не открывается сам сайт, это смотрит человек (решение 1518). Слова причины берутся из
    закрытого набора site_probe и audit_crawl, адреса сайта в них нет: текст уходит и в Telegram команды."""
    site = svc.site_of(db, cid)
    row = db.get(SitePlan, cid)
    if site is None or row is None or row.site_url != site.url:
        return None
    result = plan_svc.own_result(row.result, site.url) or {}
    stopped = plan_svc.interrupted(result) >= plan_svc.INTERRUPT_RETRIES and not plan_svc.in_progress(row)
    if not stopped and not plan_svc.failed_result(result):
        return None
    why = str(result.get("reason") or "причина неизвестна").rstrip(".")
    if stopped:
        return _step("site", False, "admin", why + ".", code="plan_interrupted")
    again = plan_svc.promised_retry(db, cid, row, site)
    then = ("Сервер повторит проверку сам, %s." % (
        "ближайшая попытка " + again.astimezone(MSK).strftime("%d.%m в %H:%M МСК") if again > datetime.now(UTC)
        else "в ближайшие минуты") if again
        else "Сейчас идет новая проверка." if plan_svc.in_progress(row) else "Сам сервер ее больше не повторит.")
    if plan_svc.address_missing(db, row, site):
        # за командой шаг не держим: верный адрес знает только клиент
        return _step("site", False, "client", "Сайт по сохраненному адресу не находится. %s Если адрес верный и сайт "
                     "открывается, запустите проверку заново в «Плане оптимизации». %s" % (ASK_ADDRESS, then),
                     code="plan_failed_address")
    return _step("site", False, "admin", "Проверить сайт не удалось: %s. %s Проверьте, что сайт открывается: тогда "
                 "владелец проекта может запустить проверку заново в «Плане оптимизации»." % (why[:1].lower() + why[1:] if why[1:2].islower() else why, then),
                 code="plan_failed")


def _site(db: Session, cid) -> dict:
    if svc.site_of(db, cid) is None:
        return _step("site", False, "client", "Клиент еще не сохранил адрес сайта.", code="no_site")
    if not gen.site_pages(db, cid):
        failed = _site_failed(db, cid)
        if failed is not None:
            return failed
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


PAGES_GAPS = {
    "none": "списка страниц нет",
    "reading": "страницы сайта еще читаются",
    "unread": "часть адресов карты сайта еще не прочитана, их прочитает следующий запуск плана оптимизации",
    "no_sitemap": "у сайта нет карты сайта, полноту проверить не по чему",
    "sitemap_partial": "карта сайта прочитана не вся",
    "list_cut": "адресов больше предела списка",
    "unanswered": "слишком много страниц не ответило, их перечитает следующий запуск плана оптимизации",
    "links_lost": "на прочитанных страницах видны не все ссылки",
    "crawl_partial": "обход сайта неполный, список обновит следующий запуск плана оптимизации",
}


def _no_draft(db: Session, cid) -> dict | None:
    """Система сама собирает план, но сейчас не может: чего не хватает и кто действует. None: план есть или система
    соберет его ближайшим проходом."""
    site = svc.site_of(db, cid)
    if site is None:
        return None
    try:
        with db.begin_nested():
            why = strategy_next.missing(db, cid, site, svc.topic_set_of(db, cid, site))
    except Exception as exc:  # noqa: BLE001 - сбой расчета не прячет остальные шаги, в журнале только тип ошибки
        log.warning("причина простоя плана не определена (%s)", type(exc).__name__)
        return _step("review", False, "admin", "Расчет плана завершился ошибкой: нужна помощь разработчика, тип "
                     "ошибки в журнале сервера.", code="error")
    if why == "pages":
        code = svc.pages_state(db, cid, site)
        text = "Система пока не соберет план: список страниц сайта неполный (%s)." % PAGES_GAPS.get(
            code, "страницы не прочитаны")
        if code == "reading":
            return _step("review", False, "system", text, code="waits_pages")
        return _step("review", False, "admin", text + " Попросите владельца проекта заново проверить сайт в "
                     "кабинете. Если не помогло, пусть он соберет стратегию. Если в ней будут темы «нужна проверка», "
                     "решите их здесь, и он соберет ее еще раз.", code="waits_pages")
    if why == "review":
        return _step("review", False, "admin", "Система не соберет новый план: темы набора ждут решения «нужна "
                     "проверка». Попросите владельца проекта собрать стратегию в кабинете, затем решите темы здесь.", code="review_left")
    if why in ("no_new_topics", "empty"):
        return _step("review", False, "admin", "Система не соберет новый план: в наборе не осталось тем для новых "
                     "статей. Нужен новый набор.", "topics_input", code="no_new_topics")
    if why == "limit":
        return _step("review", False, "admin", "Система пока не соберет новый план: месячный потолок не задан, "
                     "оплаченный объем занят или обслуживание остановлено.", code="limit")
    if why in ("topics", "brief"):  # эти шаги стоят раньше и называют действие
        return _step("review", False, "system", "Система соберет стратегию, когда будут готовы бриф и набор тем.",
                     code="not_built")
    return None


POSTPONED = ("Готовых статей хватает больше чем на %d дней. Новый план понадобится, когда запас сократится: система "
             "соберет и согласует его сама, если в наборе будут новые темы." % strategy_next.AHEAD_DAYS)


NEXT_SET = (" Статьи по действующему плану еще пишутся. Свободных тем в наборе больше нет: для следующего плана "
            "понадобится новый набор.")


def _review(db: Session, cid, view: dict, auto: bool, planned: bool, postponed: bool) -> dict:
    """`auto`: планы собирает и согласует система (решение 1267); `planned`: согласованный план действует, и устаревшая
    после него версия работы не держит; `postponed`: плана нет, но он пока и не нужен (`strategy_next.postponed`)."""
    review = view["review"]
    if review["version"] is None:
        if auto:
            return _no_draft(db, cid) or _step(
                "review", False, "system", "Стратегия еще не собрана: система соберет ее при ближайшей передаче данных "
                "авторам.", code="not_built")
        return _step("review", False, "client", "Стратегия еще не собрана: клиент собирает ее в кабинете.",
                     code="not_built")
    left = [t for t in review["topics"] if t["rule_decision"] == "check" and t["review"] is None]
    if left:
        return _step("review", False, "admin", "Тем без решения: %d. Решите по каждой ниже." % len(left), "review",
                     code="review_left")
    if postponed:
        return _step("review", True, text=POSTPONED)
    if review["stale"] and not (auto and planned):
        if auto:
            return _no_draft(db, cid) or _step(
                "review", False, "system", "Версия стратегии устарела: система соберет новую при ближайшей передаче "
                "данных авторам.", code="stale")
        return _step("review", False, "client", "Версия стратегии устарела: клиенту нужно собрать ее заново.",
                     code="stale")
    return _step("review", True, text="По всем темам «нужна проверка» есть решение.")


PLAN_REASONS = {
    "no_site": ("client", "Клиент еще не сохранил адрес сайта."),
    "not_approved": ("client", "Ждет согласования плана клиентом в кабинете."),
    "site_changed": ("client", "План устарел: после согласования сменился адрес сайта. Клиенту нужно согласовать новый."),
    "brief_changed": ("client", "План устарел: после согласования изменились сведения о компании. Клиенту нужно "
                                "согласовать новый."),
}
AUTO_PLAN_REASONS = {
    "not_approved": ("system", "Согласованного плана нет. Система соберет и согласует его, когда готовы "
                               "шаги выше."),
    "site_changed": ("system", "План устарел: после согласования сменился адрес сайта. Система соберет новый, когда "
                               "будет набор тем для этого адреса."),
    "brief_changed": ("system", "План устарел: после согласования изменились сведения о компании. Система соберет "
                                "новый, когда будет набор тем по ним."),
}


def _ymyl(db: Session, cid, plan: dict) -> tuple[dict, list]:
    """Последний шаг: проверка передачи тем в генерацию по тем же правилам, что и выгрузка."""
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
    topics = [{"key": r["key"], "query": r["primary_query"], "ymyl": cards.get(r["key"], {}).get("ymyl", "нет"),
               "ymyl_source": cards.get(r["key"], {}).get("ymyl_source", "default"),
               "client_note": (notes.get(r["key"]) or {}).get("text")} for r in prep["rows"]]
    # темы сверх оплаченного остатка в число готовых и отсеянных не входят: о них отдельная фраза
    limited = sum(1 for x in prep["skipped"] if x.get("kind") == "delivery_limit")
    limit_note = " Тем сверх оплаченного остатка, в передачу не входят: %d." % limited if limited else ""
    # часть новых тем отсеяна выгрузкой: молча готов шаг не бывает, иначе согласованная тема не будет написана и никто
    # об этом не узнает (приемка PR #833, С4)
    dropped = gen.dropped_topics(prep)
    if dropped:
        note = ("К передаче автору готова только часть плана. Тем готово к передаче: %d. Отсеяно %d из %d новых тем плана "
                "(похоже на ПДн, короткий актив, пустой запрос или нет slug; причины в ручной выгрузке): исправьте "
                "набор тем." % (len(topics), dropped, len(topics) + dropped))
        return _step("ymyl", False, "admin", note + limit_note, "topics_input", code="topics_dropped"), topics
    text = "План готов к передаче на подготовку статей."
    if any(t["ymyl"] != "нет" for t in topics):
        text = ("Для тем с особыми требованиями в брифе нужна строка «Специалист: <роль>», иначе генератор их "
                 "пропустит.")
    return _step("ymyl", True, text=text + limit_note), topics


def build(db: Session, cid, view: dict) -> dict:
    """Шаги и темы плана для передачи в генерацию. `view`: ответ экрана без шагов (набор тем, потолок, решения по темам)."""
    plan, auto = svc.approved_plan(db, cid), svc.auto_approves(db, cid)
    steps = [_tariff(view), _brief(db, cid), _site(db, cid), _topics(view)]
    # нет набора по нынешнему брифу: новый план не соберется и потом, это не ожидание
    postponed = auto and plan["status"] != "ok" and steps[-1]["done"] and strategy_next.postponed(db, cid)
    steps.append(
        _review(db, cid, view, auto, plan["status"] == "ok", postponed))
    topics = []
    if plan["status"] == "ok":
        steps.append(_step("plan", True, text="План версии %s согласован." % plan["version"], at=plan["approved_at"]))
        last, topics = _ymyl(db, cid, plan)
        steps.append(last)
    elif postponed and steps[-1]["done"]:
        steps += [_step("plan", True, text=POSTPONED, code="postponed"),
                  _step("ymyl", True, text="Новых тем для генерации пока нет: статей в запасе хватает.")]
    else:
        who, text = (AUTO_PLAN_REASONS if auto else {}).get(plan["reason"]) or PLAN_REASONS.get(
            plan["reason"], ("client", "Плана нет."))
        steps.append(_step("plan", False, who, text, code=plan["reason"] if plan["reason"] in PLAN_REASONS else "none"))
        steps.append(_step("ymyl", False, "admin", "После согласования плана.", code="after_plan"))
    review = STEPS.index("review")
    if auto and steps[review]["done"] and (steps[-1]["done"] or plan["status"] != "ok"):
        # план написан (или последняя версия пустая), а новый собрать не из чего; шаги действующего плана важнее
        gap = _no_draft(db, cid)
        code = gap["code"] if gap is not None and plan["status"] == "ok" else ""
        if code == "no_new_topics" and strategy_next.writing(db, cid):
            steps[review]["text"] += NEXT_SET  # по действующему плану еще пишут: новый набор пока никого не держит
        elif gap is not None and code != "limit":
            steps[review] = gap  # отработанный объем при действующем плане это обычный конец пакета, а не простой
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
