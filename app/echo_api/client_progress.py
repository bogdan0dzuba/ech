"""«Ход работы» клиента для команды: что сделано на пути от регистрации до вышедших статей и что мешает дальше
(поручение владельца 18.12, направление 6; карточка админки «Клиенты» и строка `cycle` в `echo-ctl numbers`).

Своих состояний модуль не заводит: он только сводит в один перечень то, что уже считают другие модули (решение 950,
перечень шагов, кодов и исполнителей в docs/decisions/950.md).
- остановка работы: `service_hold` (статус клиента, заявка на удаление, сайт отключен клиентом, решение 917) первым
  шагом, пауза публикаций (`client.publishing_paused_*`) в шаге «Статьи выходят на сайте»;
- сайт, Яндекс и данные: `client_stage` (этап аналитики и состояние Метрики и Вебмастера, решение 926);
- изучение сайта, сведения о компании, пакет, стратегия, план и передача в подготовку статей: `strategy_steps`
  (экран «Стратегия», PR #833), тот же расчет, что видит админ на экране «Стратегия»;
- блок канала входа в ech-content: `topics_input.preview` (те же коды, что у `content-input`);
- статьи и публикации: строки `article` и `publication` (канал site), без снятых статей (`withdrawn_at`);
- публикация на сайте: `client_stage.next_publish` (единый статус кабинета клиента, `publish_connection`).

Шаги (`STEPS`) идут по порядку пути, но не строго друг за другом: у каждого перечислены шаги, без которых он не
начинается (`NEEDS`). Шаг: done (сделан), blocked (не сделан, а все нужные ему шаги сделаны: он и мешает дальше), wait
(ждет другого шага, тогда `after` называет какого; или ждет даты из календаря, начала пакета: тогда `after` и `who`
пустые). Что мешает (`blockers`) это все blocked шаги: аналитика, стратегия и подключение публикации идут параллельно
(владелец: анализ не ждет блога), поэтому мешать может больше одного шага сразу. Шаг, который ждет даты, не мешает:
несделанные шаги при пустом `blockers` (в строке cycle «blocked -») возможны.
who: client (ждем клиента), team (действие команды Echo AI: админ или исполнитель), system (сделает сервер сам).

Числа Google и запросы Яндекса сюда не входят (решения 110, 153): только состояние и причина словами. Только чтение:
`echo-ctl numbers` считает этот же ход в сессии READ ONLY.
"""
from collections import Counter
from datetime import UTC, date, datetime

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from echo_api import (
    client_seat,
    page_watch_gate,
    publish_pace,
    service_activation,
    service_hold,
    site_baseline,
    strategy_steps,
    work_access,
)
from echo_api import client_stage as stage_mod
from echo_api import service_package as sp
from echo_api import strategy_service as svc
from echo_api import topics_input as tin
from echo_api.models import (
    AppUser,
    Article,
    Client,
    Connection,
    Membership,
    Publication,
    ServicePackage,
    Site,
    now,
)
from echo_api.publishing import restore_guard, service_publication
from echo_api.publishing.base import PAGE_WAIT_PREFIXES
from echo_api.publishing.live import site_target

STEPS = ("service", "site", "yandex", "data", "site_study", "company", "package", "strategy", "plan", "handoff",
         "articles", "publish_channel", "published")
TITLES = {
    "service": "Работа по клиенту не остановлена",
    "site": "Сайт добавлен",
    "yandex": "Яндекс подключен",
    "data": "Данные получены",
    "site_study": "Сайт изучен",
    "company": "Информация о компании подтверждена",
    "package": "Тариф назначен",
    "strategy": "Стратегия готова",
    "plan": "План месяца согласован",
    "handoff": "План передан в подготовку статей",
    "articles": "Статьи подготовлены",
    "publish_channel": "Публикация на сайт подключена",
    "published": "Статьи выходят на сайте",
}
NEEDS = {
    "service": (),
    "site": ("service",),
    "yandex": ("service", "site"),
    "data": ("service", "yandex"),
    "site_study": ("service", "site"),
    "company": ("service",),
    "package": ("service",),
    "strategy": ("service", "company", "site_study"),
    "plan": ("service", "strategy", "package"),
    "handoff": ("service", "plan"),
    "articles": ("service", "handoff"),
    "publish_channel": ("service", "site"),
    "published": ("service", "articles", "publish_channel"),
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
    "connect_yandex": "Яндекс не подключен: нужен доступ к Метрике и Вебмастеру. Если проект ведет сотрудник, он "
                      "отправляет клиенту ссылку: «Подключения», «Запросить доступы».",
    "reconnect_metrika": "Клиенту нужно заново разрешить доступ Яндекса к Метрике в «Подключениях».",
    "reconnect_webmaster": "Клиенту нужно заново разрешить доступ Яндекса к Вебмастеру в «Подключениях».",
    "fix_metrika": "Подключение Метрики требует действия клиента в «Подключениях».",
    "fix_webmaster": "Подключение Вебмастера требует действия клиента: права на сайт или выбор сайта.",
    "pick_counter": "Клиент не выбрал счетчик Метрики в «Подключениях».",
    "pick_host": "Клиент не выбрал сайт в Вебмастере в «Подключениях».",
    "site_setup": "Настройка сайта ждет шага: он назван в «Подключениях», карточка «Настройка сайта».",
    "setup_running": "Настройка сайта идет: счетчик и права в Вебмастере проверяются сами.",
    "tech_error_metrika": "Яндекс подключен, но проверка Метрики не прошла по технической причине: это на нашей "
                          "стороне, клиенту делать ничего не нужно.",
    "tech_error_webmaster": "Яндекс подключен, но права на сайт в Вебмастере проверить не удалось по технической "
                            "причине: это на нашей стороне, клиенту делать ничего не нужно.",
    "wait_first_data": "Яндекс подключен, права на сайт в Вебмастере еще не подтверждены: проверка идет вместе со "
                       "сбором, раз в сутки. Состояние источников видно в карточке: «Техническое», «Что подключено».",
}


def _yandex(stage: str, sources: dict, setup: dict | None) -> dict:
    if stage == "analytics_connected":
        return _step("yandex", True, "ok", text="Счетчик Метрики и сайт Вебмастера выбраны.")
    action = stage_mod.next_action(stage, sources, setup)
    code = action["code"]
    text = _YANDEX_TEXT.get(code, "Подключение Яндекса не закончено.")
    if action.get("reason"):
        code = "%s.%s" % (code, action["reason"])
    return _step("yandex", False, code, action["who"], text)


_WM_WAIT_TEXT = {
    "wm_not_loaded": "Яндекс еще собирает данные по сайту: так бывает, если он недавно добавлен. "
                     "Проверяем раз в сутки.",
    "wm_not_indexed": "Яндекс отвечает, что сайта нет в поиске: у нового это обычно, у давно работающего проверить, "
                      "не закрыт ли он от поиска.",
}


def _data(stage: str, sources: dict, setup: dict | None = None) -> dict:
    """Данные Метрики и Вебмастера. Правило и исполнитель те же, что у `client_stage.next_action` карточки (решение
    926): ждем первые данные и данные давние за командой (сбор на нашей стороне), остальное шаг «Яндекс подключен»."""
    if stage != "analytics_connected":
        return _step("data", False, "after_yandex", "client", "После подключения Метрики и Вебмастера.")
    action = stage_mod.next_action(stage, sources, setup)
    code = action["code"]
    if code == "site_setup" and sources["metrika"]["state"] == "no_visits":  # визитов нет, и причина известна
        return _step("data", False, "%s.%s" % (code, action["reason"]), action["who"], _YANDEX_TEXT[code])
    if code == "site_setup":  # данные это не держит
        code = stage_mod.next_action(stage, sources)["code"]
    if code == "wait_first_data" and action.get("reason") in _WM_WAIT_TEXT:
        return _step("data", False, "%s.%s" % (code, action["reason"]), "team", _WM_WAIT_TEXT[action["reason"]])
    if code == "wait_first_data":
        return _step("data", False, code, "team", "Ждем первые данные Метрики или Вебмастера: сбор идет раз в сутки. "
                                                 "Если данных нет больше суток, причина в карточке: "
                                                 "«Техническое», «Что подключено».")
    # решение 946: техническая ошибка сбора за нами; визитов за период нет это не сбой
    if code in ("tech_error_metrika", "tech_error_webmaster"):
        return _step("data", False, code, "team", "Техническая ошибка сбора %s: сбор повторится сам, если держится "
                     "дольше полутора суток, смотреть журнал сервера." % (
                         "Метрики" if code.endswith("metrika") else "Вебмастера"))
    if code == "check_counter":
        return _step("data", False, code, "client", "Метрика подключена, визитов за период нет: если счетчик "
                                                   "поставлен давно, клиенту проверить, что он стоит на сайте.")
    if code == "visits_delayed":
        return _step("data", True, code, text="Метрика подключена, визиты за последние дни есть: в числа для "
                                             "анализа они попадут через несколько дней.")
    if code == "data_stale":
        return _step("data", False, code, "team", "Данные Яндекса давно не обновлялись: подключение живо, а сбор не "
                                                 "пишет числа. Это на нашей стороне.")
    return _step("data", True, "ok", text="Данные Метрики и Вебмастера идут.")


def _publish_channel(has_site: bool, publish: dict | None) -> dict:
    nxt = stage_mod.next_publish(has_site, publish)
    if nxt["code"] == "none":
        return _step("publish_channel", True, "ok", text="Канал публикации подключен или статьи ставит клиент.")
    text = {
        "publish_unknown": "Состояние публикации не прочиталось: нет данных.",
        "publish_action_required": "Клиент не выбрал, как статьи будут выходить на сайт («Подключение блога»).",
        "publish_developer_pending": "Публикацию подключает помощник клиента (ИИ-агент или разработчик).",
        "publish_team_pending": "Доступ клиент дал, подключение публикации за командой Echo AI.",
        "format_pending": "Доступ к репозиторию клиент дал. Подтвердите формат статьи: карточка клиента, "
                          "«Техническое», «Формат статьи».",
        "publish_error": "«Подключение блога» перестало работать: клиенту нужно обновить доступ.",
    }.get("format_pending" if nxt.get("reason") == "format_pending" else nxt["code"],
          "Публикация статей не подключена.")
    text = {
        "blog_dns": "Домен блога подтвержден, но блог пока не откроется: клиенту нужно исправить запись домена.",
        "blog_address": "Домен блога подтвержден, но блог пока не откроется: адрес не готов с нашей стороны.",
        "dns_pending": "Блог заведен, ждем запись домена: ее добавляет тот, кто управляет доменом клиента.",
        "no_access": "Доступа к сайту для публикации нет: его дает клиент («Подключение блога»).",
        "format_confirm": "Доступ к репозиторию есть. Формат статьи подтверждает владелец кабинета на экране "
                          "«Подключение блога».",
        "format_article": "Доступ к репозиторию есть, но на сайте нет ни одной статьи: пока клиент не опубликует хотя "
                          "бы одну, адрес статей не проверить. После нее репозиторий изучают заново "
                          "(«Подключение блога»).",
    }.get(nxt.get("reason") or "", text)
    code = nxt["code"] + ("." + nxt["reason"] if nxt.get("reason") else "")
    return _step("publish_channel", False, code, nxt["who"], text)


# --- стратегия (strategy_steps) -------------------------------------------------------------------------------------

def _from_strategy(key: str, s: dict, prefix: str = "") -> dict:
    """Шаг «Стратегии» под своим ключом: слова, код и «кто» те же; admin экрана «Стратегия» здесь команда (team)."""
    return _step(key, s["done"], prefix + s["code"], _WHO_OF_STRATEGY.get(s["who"] or "", "team"), s["text"],
                 s.get("at"))


# Остановка работы по клиенту (service_hold): кто действует. Сайт отключил клиент (решение 917), остальное решает
# команда: статус клиента в «Финансах», заявка на удаление (решение по ней за командой).
_HOLD = {
    "site_off": ("client", "Клиент отключил сайт в кабинете: работа по сайту стоит, пока он не включит его."),
    "deletion_request": ("team", "Клиент подал заявку на удаление данных: работа остановлена до решения по заявке."),
    "deletion_overdue": ("team", "Заявка клиента на удаление данных просрочена: работа остановлена, нужно решение."),
    "deletion_approved": ("team", "Удаление данных клиента одобрено: работа остановлена."),
    "deleted": ("team", "Данные клиента удалены: работа остановлена."),
    "closed": ("team", "Клиент закрыт (статус клиента): работа остановлена."),
    "suspended": ("team", "Обслуживание клиента приостановлено (статус клиента): работа остановлена."),
}


def _service(db: Session, client: Client) -> dict:
    """Первый шаг: работа не остановлена (`service_hold`). Остановка мешает раньше всего остального: остальные
    несделанные шаги ждут ее (wait), поэтому ни один не говорит «сделает сервер», пока работа стоит."""
    reason = service_hold.service_hold(db, client.id)
    if reason is None:
        return _step("service", True, "ok")
    who, text = _HOLD.get(reason, ("team", "Работа по клиенту остановлена: %s." % reason))
    return _step("service", False, reason, who, text)


def _company(s: dict) -> dict:
    """Сведения о компании: подтверждение сохраненного брифа ожидается от владельца проекта."""
    return _from_strategy("company", s)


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
    три запроса на любое число клиентов и проверка режима (около трех запросов) у тех, у кого есть статьи, которые
    режим вправе принять. Нет строк: пустые счетчики (у клиента статей нет, это не «нет данных»)."""
    ids = list(client_ids)
    out = {cid: {"articles": Counter(), "pubs": Counter(), "needs_human": 0, "page_wait": 0, "index_wait": 0}
           for cid in ids}
    page = and_(Publication.status == "awaiting", or_(*(Publication.target.startswith(p) for p in PAGE_WAIT_PREFIXES)))
    # PR держим мы сами: запрет новых статей (page_watch_gate)
    held = and_(Publication.status == "awaiting", func.coalesce(Publication.last_reason, "") == "index_share_hold")
    held = held.label("held")
    page = func.coalesce(page, False).label("page")  # ждет страницу (Тильда, блог на поддомене), а не слияния у клиента
    if not ids:
        return out
    for cid, status, n in db.execute(
            select(Article.client_id, Article.status, func.count())
            .where(Article.client_id.in_(ids), Article.withdrawn_at.is_(None))
            .group_by(Article.client_id, Article.status)):
        out[cid]["articles"][status] = n
    review = [cid for cid in ids if out[cid]["articles"]["in_review"]]
    # режим и оплата считаются по каждому проекту, но только там, где принимать есть что
    for cid, ready in (service_publication.acceptable_by_client(db, review) if review else {}).items():
        if service_publication.releases(db, cid, now()):
            a = out[cid]["articles"]
            a["automatic"], a["in_review"] = len(ready), a["in_review"] - len(ready)
            out[cid]["articles"] = +a  # без нулей: сводка печатает каждый статус
    for cid, status, human, waits, stands, n in db.execute(
            select(Publication.client_id, Publication.status, Publication.needs_human, page, held, func.count())
            .join(Article, Article.id == Publication.article_id)
            .where(Publication.client_id.in_(ids), Publication.channel == "site", Article.withdrawn_at.is_(None))
            .group_by(Publication.client_id, Publication.status, Publication.needs_human, page, held)):
        out[cid]["pubs"][status] += n
        if waits:
            out[cid]["page_wait"] += n
        if stands:
            out[cid]["index_wait"] += n
        if human:
            out[cid]["needs_human"] += n
    return out


def site_queue(db: Session, client: Client, now: datetime) -> tuple[str, date | datetime | None]:
    """Что публикатор сделает со строками `pending` сайта клиента: те же проверки, что в `Publisher.claim`, только
    чтение. Строку `pending` импорт создает сразу, еще до согласования, поэтому сама по себе она не очередь.

    ("", None): брать нечего (нет согласованной или допустимой к автосогласованию статьи). ("go", None): возьмет.
    ("date", когда): дата по календарю впереди. ("starts", день): оплаченный пакет еще не начался. Остальное без
    человека не выйдет: "manual" (взята на ручную публикацию), "restore_hold", "work_access", "limit_zero",
    "auto_blocked", "index_share_hold" (docs/PAGE-WATCH.md, раздел 3: снимется само), "baseline_missing",
    "baseline_unsealed". "restore_check": все наступившие строки помечены после восстановления базы, публикатор сначала
    сверяет, не вышли ли они, и до этого не отправляет (решение 86).
    ("baseline_wait", None): первая статья ждет чисел для среза (site_baseline.auto_plan). Паузу клиента и
    service_hold проверяют отдельные шаги.
    Паузы повтора (`not_before`) и суточный предел после вышедших статей не учитываются: они короче порога застоя."""
    rows = db.execute(select(Publication, Article).join(Article, Article.id == Publication.article_id)
                      .where(Publication.client_id == client.id, Article.client_id == client.id,
                             Publication.channel == "site", Publication.status == "pending",
                             Article.withdrawn_at.is_(None))).all()
    if not rows:
        return "", None
    today = now.astimezone(service_publication.MSK).date()
    # тот же отбор, что service_publication.candidate; статьи, которые клиент ставит на сайт сам, ждут его решения
    selected = select(Client.id).where(Client.id == client.id, service_activation.candidate(Client.id, today))
    auto_on = (db.scalar(selected) is not None and not service_activation.client_approves(db, client)
               and site_target(db, client.id)["reason"] != "manual_section")
    due, later = [], []
    for pub, art in rows:
        if art.status == "approved" and art.approved_sha256 == art.content_sha256:
            auto = False
        elif auto_on and service_publication.approvable(db, art):
            auto = True
        else:
            continue
        if art.publish_after is not None and art.publish_after > now:
            later.append(art.publish_after)
        else:
            due.append((pub, art, auto))
    if not due:
        return ("date", min(later)) if later else ("", None)
    due = [row for row in due if row[0].mode == "auto"]
    if not due:
        return "manual", None
    if restore_guard.held_readonly(db):
        return "restore_hold", None
    due = [row for row in due if not row[0].restore_check]  # как `Publisher.claim`: такую строку он не захватывает
    if not due:
        return "restore_check", None
    if not work_access.allows(db, client.id, "publish"):
        return "work_access", None
    if publish_pace.site_limit(db, client, now) <= 0:
        return "limit_zero", None
    if page_watch_gate.blocked(db, client.id, now):
        return "index_share_hold", None
    enabled = service_publication.enabled(db, client.id, now)
    if enabled and not service_publication.site_allowed(db, client.id, now):
        # при включенной автопубликации публикатор пропускает и статьи, согласованные клиентом
        pkg = sp.open_package(db, client.id)
        site_id = db.scalar(select(Site.id).where(Site.client_id == client.id))
        if pkg is not None and pkg.started_on > today and service_activation.eligibility(
                db, client.id, site_id, pkg.id, today) is None:
            return "starts", pkg.started_on
        return "auto_blocked", None

    def takes(art, auto: bool) -> bool:
        if auto:
            return enabled  # адрес сменился: автосогласование откажет
        return not service_publication.service_approved(db, art) or service_publication.authorized(db, art, now)

    if not any(takes(art, auto) for _, art, auto in due):
        return "auto_blocked", None
    gate = site_baseline.publish_gate(db, client.id)
    if gate is None:
        return "go", None
    plan = site_baseline.auto_plan(db, client.id, now)[0]
    return {"seal": "go", "wait": "baseline_wait"}.get(plan, gate), None


def numbers_wait(db: Session, client: Client, now: datetime) -> bool:
    """Наступившие статьи стоят только потому, что перед первой статьей ждем числа сайта для среза (решение 1313).
    False, если есть причина важнее: пауза, остановка обслуживания, нет рабочей площадки."""
    return (client.publishing_paused_at is None and site_queue(db, client, now)[0] == "baseline_wait"
            and service_hold.service_hold(db, client.id, now) is None and bool(site_target(db, client.id)["ready"]))


def held_by_numbers(pub: Publication | None, publish_after: datetime | None, now: datetime) -> bool:
    """Строка из тех, кого держит `numbers_wait`: дата наступила, публикатор ее еще не брал."""
    return (pub is not None and pub.status == "pending" and pub.mode == "auto" and not pub.restore_check
            and (publish_after is None or publish_after <= now))


def unqueued(db: Session, client: Client) -> bool:
    """У согласованной статьи нет строки публикации или текст изменился после согласования: публикатор ее не возьмет,
    сколько бы других статей ни вышло и ни стояло в очереди."""
    known = select(Publication.id).where(
        Publication.article_id == Article.id, Publication.channel == "site",
        or_(Publication.status != "pending", Article.approved_sha256 == Article.content_sha256))
    return db.scalar(select(Article.id).where(
        Article.client_id == client.id, Article.status == "approved", Article.withdrawn_at.is_(None), ~known.exists())
        .limit(1)) is not None


def hand_queue(db: Session, client: Client, now: datetime) -> str:
    """Наступившая согласованная статья, взятая на ручную публикацию: "" нет такой, "manual" сервер выдаст ее текст,
    иначе почему пока не выдаст (те же проверки, что у выдачи: `content.site_ready`). `site_queue` ее не видит,
    когда рядом есть статья для публикатора."""
    if db.scalar(select(Publication.id).join(Article, Article.id == Publication.article_id).where(
            Publication.client_id == client.id, Publication.channel == "site", Publication.status == "pending",
            Publication.mode == "manual", Article.status == "approved", Article.withdrawn_at.is_(None),
            Article.approved_sha256 == Article.content_sha256,
            or_(Article.publish_after.is_(None), Article.publish_after <= now)).limit(1)) is None:
        return ""
    if restore_guard.held_readonly(db):
        return "restore_hold"
    # Срез система снимает при взятии статьи. Если его нет уже после (сменили адрес сайта), его снимет выдача текста.
    plan = site_baseline.manual_state(db, client.id, now)
    if plan == "manual":
        return site_baseline.publish_gate(db, client.id) or "manual"
    return "baseline_wait" if plan == "wait" else "manual"


def queue_state(db: Session, client: Client, now: datetime) -> tuple[str, date | datetime | None]:
    """`site_queue`, а при пустой очереди еще "no_publication" (`unqueued`). У взятой на ручную публикацию вместо
    "manual" причина, по которой сервер ее пока не выдаст (`hand_queue`)."""
    state, when = site_queue(db, client, now)
    if state == "manual":
        state = hand_queue(db, client, now) or state
    return (state, when) if state or not unqueued(db, client) else ("no_publication", None)


QUEUE_STOP = {
    "no_publication": ("approved_no_publication", "Согласованная статья есть, а публикации по ней нет: проверьте "
                                                  "публикатор."),
    "manual": ("manual_pending", "Статья взята на ручную публикацию: сама она не выйдет, ее нужно выложить и отметить "
                                 "вышедшей в кабинете."),
    "restore_hold": ("restore_hold", "После восстановления базы публикации остановлены до ручной сверки."),
    "work_access": ("work_access", "Публикация остановлена: у проекта нет допуска к работе."),
    "limit_zero": ("limit_zero", "Дневной предел публикаций на сайт равен нулю: статьи не выходят."),
    "auto_blocked": ("auto_publish_blocked", "Статью приняла система, но выпуск сейчас не разрешен: проверьте, "
                                             "включена ли автопубликация, пакет, допуск к работе и адрес сайта."),
    "index_share_hold": ("index_share_hold", "Новые статьи стоят: Google берет мало страниц сайта или последних "
                                             "статей, или свежей проверки нет. Запрет поставила проверка страниц или "
                                             "владелец проекта, причина в "
                                             "«Аналитика», «Страницы и статьи»."),
    "baseline_missing": ("baseline_missing", "Исходный срез сайта система снять не смогла: снимите его кнопкой "
                                             "«Срез», без него первая статья не выйдет."),
    "baseline_unsealed": ("baseline_unsealed", "Исходный срез сайта не зафиксирован: без этого первая статья не "
                                               "выйдет."),
}


def _articles(counts: dict) -> dict:
    a = counts["articles"]
    total = sum(n for k, n in a.items() if k != "rejected")  # отклоненная клиентом статья не подготовлена к выходу
    if total == 0:
        return _step("articles", False, "none_yet", "team",
                     "Статей еще нет: их пишут исполнители Echo AI по согласованному плану месяца.")
    if a["in_review"]:
        return _step("articles", True, "waiting_client",
                     text="Подготовлено статей (без отклоненных): %d. Ждут согласования: %d." % (
                         total, a["in_review"]))
    return _step("articles", True, "ok", text="Подготовлено статей (без отклоненных): %d." % total)


def _by_date(text: str) -> dict:
    """Шаг ждет даты из календаря или начала пакета: никто не должен действовать (не мешает и не застой)."""
    out = _step("published", False, "scheduled", None, text)
    out["waits_date"] = True
    return out


def _package(tariff: dict) -> dict:
    """Пакет назначен с датой начала впереди: тоже ждет даты, действовать некому."""
    out = _from_strategy("package", tariff)
    if tariff["code"] == "future":
        out.update(who=None, waits_date=True)
    return out


def _published(counts: dict, paused: str | None = None, queue: tuple = ("", None)) -> dict:
    """Сбой и пауза проверяются раньше «вышло»: вышедшая статья не прячет сбой или остановку следующих (приемка
    PR 950, Д2 и Д3). paused: роль, поставившая паузу публикаций (client или admin), или None. queue:
    `queue_state`."""
    a, p = counts["articles"], counts["pubs"]
    out = "Вышло статей на сайте: %d. " % p["published"] if p["published"] else ""
    if paused == "client":
        return _step("published", False, "paused_client", "client",
                     out + "Клиент поставил публикации на паузу в кабинете: статьи не выходят, пока он ее не снимет.")
    if paused is not None:
        return _step("published", False, "paused_admin", "team",
                     out + "Публикации на паузе, ее поставила команда: снимите паузу в «Действиях» карточки.")
    if p["failed"] or p["unknown"] or counts["needs_human"]:
        return _step("published", False, "publish_problem", "team",
                     out + "Публикация статьи не прошла или ее итог неизвестен: разберите в «Ждет решения».")
    state, when = queue
    if p["published"]:  # остановку следующих шаг называет, но сделанным остается: о ней не оповещаем (решение 950)
        stop = QUEUE_STOP[state][1] if state in QUEUE_STOP and not p["publishing"] else ""
        return _step("published", True, "ok", text=(out + stop).strip())
    if p["awaiting"] and p["awaiting"] == counts.get("page_wait", 0):
        return _step("published", False, "waiting_page", "system",
                     "Статья передана в блог, ждем, когда откроется ее страница: проверяем сами.")
    if p["awaiting"] and p["awaiting"] == counts.get("index_wait", 0):
        return _step("published", False, "index_share_hold", None, QUEUE_STOP["index_share_hold"][1])
    if p["awaiting"]:
        return _step("published", False, "waiting_site_merge", "client",
                     "Статья отправлена на сайт клиента и ждет слияния или сборки на его стороне.")
    if p["publishing"] or state == "go":
        return _step("published", False, "queued", "system", "Статья в очереди публикации.")
    if state == "date":
        day = when.astimezone(service_publication.MSK).strftime("%d.%m.%Y")
        return _by_date("Статья выйдет по календарю %s." % day)
    if state == "starts":
        return _by_date("Статья выйдет после начала пакета %s." % when.strftime("%d.%m.%Y"))
    if state == "baseline_wait":
        return _by_date("Перед первой статьей ждем числа сайта для исходного среза, обычно не дольше суток.")
    if state == "restore_check":  # сверку делает сервер; если он с ней не справится, строка уйдет в «Ждет решения»
        return _step("published", False, "restore_check", "system",
                     "После восстановления базы сервер сверяет, не вышла ли статья раньше: до этого он ее не "
                     "отправляет.")
    if state == "index_share_hold":  # запрет снимется сам: не застой
        return _step("published", False, state, None, QUEUE_STOP[state][1])
    if state:
        code, text = QUEUE_STOP[state]
        return _step("published", False, code, "team", text)
    if a["in_review"]:
        return _step("published", False, "waiting_client_approval", "client",
                     "Ждем, когда клиент согласует статью в кабинете («Статьи»).")
    if a["revision_requested"]:
        return _step("published", False, "revision_requested", "team", "Клиент вернул статью на доработку.")
    return _step("published", False, "nothing_approved", "team", "Согласованных статей нет.")


# --- сборка -----------------------------------------------------------------------------------------------------------

TARIFF_HOLD = ("Статья готова, согласовывать ее не нужно, но выход держит тариф клиента: проверьте тариф. После "
               "этого она встанет в очередь по своей дате и объему тарифа.")


def _tariff_hold(db: Session, client: Client, step: dict, counts: dict, state: str, now_: datetime) -> str | None:
    """Готовые статьи держит только тариф: причина (`service_publication.tariff_hold`), а шаг получает общие слова.
    Точную причину видит лишь сотрудник с правом на тарифы (`client_overview`), как и в решении 1682."""
    review = counts["articles"]["in_review"] + counts["articles"]["automatic"]
    if step["code"] not in ("waiting_client_approval", "auto_publish_blocked", "ok") or not (
            review or state == "auto_blocked"):
        return None
    ready = len(service_publication.acceptable_ids(db, client.id)) if review else 0
    reason = service_publication.tariff_hold(db, client, now_) if ready or state == "auto_blocked" else None
    if reason is None:
        return None
    text = TARIFF_HOLD
    if review > ready:
        text += " Остальные статьи на рассмотрении ждут согласования («Статьи»)."
    if step["done"]:  # статьи уже выходили: шаг остается сделанным, остановку называет словами (решение 950)
        out = "Вышло статей на сайте: %d." % counts["pubs"]["published"]
        step["text"] = "%s %s" % (out if state == "auto_blocked" else step["text"], text)  # другую остановку не прячем
    else:
        step.update(code="tariff_hold", who="team", text=text)
    return reason


def _states(steps: list[dict]) -> None:
    done = {s["key"] for s in steps if s["done"]}
    for s in steps:
        dated = s.pop("waits_date", False)
        if s["done"]:
            s["state"] = "done"
        elif all(n in done for n in NEEDS[s["key"]]):
            if dated:  # ждет даты из календаря: не мешает и не застой (приемка PR 964, Д1)
                s["state"], s["who"], s["after"] = "wait", None, []
            else:
                s["state"] = "blocked"
        else:
            s["state"] = "wait"
            s["who"] = None  # ждет другого шага: действует не он
            s["after"] = [TITLES[n] for n in NEEDS[s["key"]] if n not in done]


# Проект ведет сотрудник: клиент подключил доступы по ссылке и в кабинет не входит, эти шаги делает сотрудник (№1206)
STAFF_DOES = {
    ("company", "none"): "Анкета о компании пустая: заполните ее за клиента на экране «О компании».",
    ("company", "incomplete"): "В анкете о компании не заполнены обязательные поля: дополните ее за клиента.",
    ("company", "not_approved"): "Сведения о компании не подтверждены: проверьте их в «О компании» "
                                 "или в карточке клиента.",
    ("publish_channel", "publish_action_required.place_unknown"): "Не выбрано, как статьи будут выходить на "
                                                                 "сайт: «Подключения», «Подключение блога».",
    ("publish_channel", "publish_action_required.format_confirm"): "Формат статьи ждет подтверждения: подтвердите "
                                                                  "его за клиента («Подключение блога»).",
    ("publish_channel", "publish_action_required.format_article"): "На сайте нет ни одной статьи, адрес статей не "
                                                                  "проверить: попросите клиента опубликовать одну и "
                                                                  "изучите репозиторий заново («Подключение блога»).",
}
# черновик «О компании» с сайта ждет человека: слова общие, а в проекте сотрудника проверяет и подтверждает он
STAFF_DRAFT = ("draft_ready", "draft_gaps", "draft_unread")
APPROVE = "Статья ждет согласования: клиент в кабинет не входит, согласуйте ее вы («Статьи»)."


def _staff_runs(db: Session, client_id) -> bool:
    """У проекта есть владелец, и все его владельцы сотрудники."""
    roles = db.scalars(select(AppUser.platform_role).join(Membership, Membership.user_id == AppUser.id).where(
        Membership.client_id == client_id, Membership.role == "owner")).all()
    return bool(roles) and "client" not in roles


def staff_publish(db: Session, client_id, nxt: dict) -> dict:
    """Ответ `client_stage.next_publish` для карточки: исполнитель тот же, что у шага «публикация» в «Ходе работы»."""
    code = nxt["code"] + ("." + nxt["reason"] if nxt.get("reason") else "")
    ours = nxt["who"] == "client" and ("publish_channel", code) in STAFF_DOES and _staff_runs(db, client_id)
    return {**nxt, "who": "team"} if ours else nxt


def build(db: Session, client: Client, info: dict | None = None, publish: dict | None = None,
          counts: dict | None = None) -> dict:
    """Ход работы одного клиента. `info`, `publish`, `counts`: уже посчитанное вызывающим (карточка, numbers), чтобы
    не считать дважды; нет: считается здесь. Ответ: steps (по порядку STEPS), blockers (ключи blocked шагов), codes
    (короткие коды для numbers и оповещений), articles и pubs (счетчики по статусам), tariff_hold (чем именно тариф
    держит готовые статьи: наружу не отдается, слова выбирает `client_overview`)."""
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
    moment = datetime.now(UTC)
    queue = queue_state(db, client, moment)
    view = strategy_steps.screen(db, cid)
    st = {s["key"]: s for s in view["steps"]}

    steps = [
        _service(db, client),
        _step("site", has_site, "ok" if has_site else "no_site", "client",
              "" if has_site else "Клиент еще не сохранил адрес сайта в «Подключениях»."),
        _yandex(stage, sources, info["setup"]),
        _data(stage, sources, info["setup"]),
        _from_strategy("site_study", st["site"]),
        _company(st["brief"]),
        _package(st["tariff"]),
        _strategy(st),
        _from_strategy("plan", st["plan"]),
        _handoff(db, client, st["ymyl"], view["plan_topics"]),
        _articles(counts),
        _publish_channel(has_site, publish),
        _published(counts, client.publishing_paused_role if client.publishing_paused_at is not None else None, queue),
    ]
    hold = _tariff_hold(db, client, steps[-1], counts, queue[0], moment)
    if _staff_runs(db, cid):
        for s in steps:
            text = STAFF_DOES.get((s["key"], s["code"]))
            # вошедший клиент согласует статьи сам (client_seat); до входа и после закрытия входа это делает сотрудник
            if s["code"] == "waiting_client_approval" and client_seat.joined(db, cid) is None:
                text = APPROVE
            if text:
                s.update(who="team", text=text)
            elif s["key"] == "company" and s["code"] in STAFF_DRAFT:
                s["who"] = "team"
    _states(steps)
    blockers = [s["key"] for s in steps if s["state"] == "blocked"]
    return {"steps": steps, "blockers": blockers, "done": sum(1 for s in steps if s["done"]), "total": len(steps),
            "articles": dict(counts["articles"]), "pubs": dict(counts["pubs"]),
            "codes": _codes(db, client, steps, view, counts), "tariff_hold": hold}


def _handoff(db: Session, client: Client, ymyl: dict, plan_topics: list) -> dict:
    """Готовность к передаче (шаг `ymyl` в strategy_steps, канал входа не закрыт: коды topics_input.preview, те же, что
    у content-input) и подтвержденная передача (`plan_handed_at`) различаются: шаг сделан только после подтверждения.
    Допуск проверяется и после передачи. Частичный план (`topics_dropped`) остается за командой, даже если подходящие
    темы уже переданы и клиент видит «План передан»."""
    if not ymyl["done"]:
        return _from_strategy("handoff", ymyl)
    blocked = tin.preview(db, client)["blocked"]
    if blocked is not None:
        text = {"public_client": "Собственный клиент Echo AI: план не уходит в генерацию автоматически (#440).",
                "service_hold": "Обслуживание клиента остановлено: план в подготовку статей не идет.",
                "slug_random": "У клиента случайное имя папки: переименуйте клиента вручную, иначе вход не выдается.",
                }.get(blocked["code"], "Канал входа для подготовки статей закрыт: %s." % blocked["code"])
        return _step("handoff", False, "input_" + blocked["code"], "team", text)
    if not plan_topics:
        return _step("handoff", True, "not_required", text=ymyl["text"])
    plan = svc.approved_plan(db, client.id)
    handed = svc.plan_handed_at(db, client.id, plan["plan_sha"]) if plan["status"] == "ok" else None
    if handed is None:
        return _step("handoff", False, "awaiting_delivery", "system",
                     "План готов, передаем его в подготовку статей. Это идет само. Если через сутки ничего не "
                     "изменилось, напишите техническому администратору: передачу нужно проверить.")
    return _step("handoff", True, "ok", text="План передан в подготовку статей.", at=handed)


# Состояния шага «Статьи выходят», которые от оплаты не зависят
_PUBLIC_PUBLISHED = ("paused_client", "paused_admin", "publish_problem", "waiting_page", "waiting_site_merge")


def _named_blocked(client: Client, steps: list[dict]) -> list[dict]:
    """Шаги, которые мешают, без признака оплаты внешнего клиента: у него кто и почему ждет статью, зависит от нее."""
    return [s for s in steps if s["state"] == "blocked"
            and (client.internal or s["key"] != "published" or s["code"] in _PUBLIC_PUBLISHED)]


def _codes(db: Session, client: Client, steps: list[dict], view: dict, counts: dict) -> dict:
    """Короткие коды для строки `cycle` в numbers: только закрытые наборы и числа, без имен, адресов и текста тем.
    Журнал запуска публичный, поэтому признака оплаты внешнего клиента здесь нет: принятое системой считается вместе с
    ожидающим согласования, а шаг «Статьи выходят» назван, только когда его причина от оплаты не зависит."""
    cid = client.id
    by = {s["key"]: s for s in steps}
    articles = Counter(counts["articles"])
    articles["in_review"] += articles["automatic"]
    review = view["review"]
    left = sum(1 for t in review.get("topics") or [] if t["rule_decision"] == "check" and t["review"] is None)
    ymyl_left = sum(1 for t in view.get("plan_topics") or [] if not t["ymyl"])
    ts = view["topic_set"]
    return {
        "service": by["service"]["code"],
        "blocked": ",".join("%s/%s" % (s["key"], s["who"]) for s in _named_blocked(client, steps)) or "-",
        "package": package_state(db, cid), "cap": by["package"]["code"], "articles_per_month": view["month_articles"],
        "brief": by["company"]["code"], "pages": by["site_study"]["code"], "index": _index(db, cid),
        "topics": "none" if ts is None else ("stale" if ts["brief_sha"] != view["brief_sha"] else "loaded"),
        "review_left": left, "plan": by["plan"]["code"], "ymyl_left": ymyl_left, "handoff": by["handoff"]["code"],
        "articles": ",".join("%s:%d" % (k, articles[k]) for k in ARTICLE_STATUSES if articles[k])
        or "0",
        "pubs": ",".join("%s:%d" % (k, counts["pubs"][k]) for k in PUB_STATUSES if counts["pubs"][k]) or "0",
    }


def _index(db: Session, cid) -> str:
    """Полнота списка страниц кодом: от нее зависит, допустит ли стратегия новую тему."""
    site = svc.site_of(db, cid)
    return "none" if site is None else svc.pages_state(db, cid, site)


def package_state(db: Session, client_id) -> str:
    """none (пакетов не было), active (открыт), ended (все закрыты): для строки cycle, рядом с источником потолка."""
    rows = db.execute(select(ServicePackage.closed_at).where(ServicePackage.client_id == client_id)).all()
    if not rows:
        return "none"
    return "active" if any(r.closed_at is None for r in rows) else "ended"
