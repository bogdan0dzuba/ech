"""Чего не хватает у клиента и без него не сделать: готовое объяснение, которое сотрудник отправляет в группу клиента
ботом или скачивает (слова Кати 28.12.2026: «чтобы мы готовое объяснение отправляли»). Описание: docs/ADMIN.md, 4б-3.

Просим только то, чего не можем сами: клиенты не технические, и каждая лишняя просьба хуже ее отсутствия. Повторы
страниц, слабые тексты, отправку карты сайта в Вебмастер и все, что делает движок, сюда не добавлять. Только когда
отправку раз за разом не принимает сам Яндекс, просим вписать карту в robots.txt: там он находит ее сам (Issue #2191).

Данные только сохраненные: причины Яндекса (search_problem), его советы о регионе и справочнике (wm_snapshot), чтение
карты сайта и отправка ее в Вебмастер (wm_sync, журнал webmaster.sitemap_submit), запись домена блога, ссылка на него
с главной (page_check), анкета и «О компании». Сайты и Яндекс
здесь не опрашиваются. Причин и чисел Google нет ни на экране, ни в тексте: Telegram посторонний, а сотруднику без
доступа к кабинету клиента их не показываем (решение 110).
"""
import hashlib
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import NamedTuple

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from echo_api import (
    access_site,
    audit_pdf,
    blog_link,
    client_rows,
    domain_names,
    facts_need,
    search_problems,
    service_hold,
    site_plan_service,
    site_probe,
    tg_format,
    webmaster_sitemap,
)
from echo_api.models import (
    AuditLog,
    ClientBlog,
    NotifyChat,
    PageCheck,
    RepoAccess,
    SearchProblem,
    Site,
    SitePlan,
    SiteProbe,
    WmSnapshot,
    WmSync,
    WpCredential,
    now,
)
from echo_api.yandex_api import host_of

FRESH = timedelta(days=7)  # старше: могли уже исправить, клиента зря не просим
OPENED = timedelta(days=3)  # столько верим своей проверке «сайт открывается»
AGAIN = timedelta(days=7)  # отправили и не исправлено: через столько снова подсвечиваем
UNSURE = timedelta(days=1)  # Telegram отправку не подтвердил: сообщение могло и не дойти, напоминаем раньше
ONCE = ("card", "region", "reviews", "blog_link")  # не поломка, а просьба: повторяем не раньше REMEMBER
FACTS = "facts"  # не поломка, а вопросы: снова только после ответа клиента или нового набора тем (_answered)
GROUPS = ("group", "supergroup")
SEND, RESULT = "notify.ask_send", "notify.ask_result"
# журнал сборщика Вебмастера: каждая отправка карты и «Вебмастер ее уже знает» после отказов
SUBMIT, KNOWN = "webmaster.sitemap_submit", "webmaster.sitemap_known"
REMEMBER = timedelta(days=90)

# код причины Яндекса -> код просьбы. Остальные причины либо чиним сами, либо клиент их не решает
YANDEX = {
    "DNS_ERROR": "domain", "CONNECT_FAILED": "unavailable", "MAIN_PAGE_ERROR": "unavailable",
    "URL_ALERT_5XX": "pages", "SSL_CERTIFICATE_ERROR": "ssl", "THREATS": "threats",
    "DISALLOWED_IN_ROBOTS": "robots", "ERRORS_IN_SITEMAPS": "sitemap_errors", "SLOW_AVG_RESPONSE_TIME": "slow",
}
# советы Яндекса, а не помехи поиску: в search_problem и сообщения о непопадании в поиск не идут, читаем из снимка
CARD, REGION = "NOT_IN_SPRAV", "NO_REGIONS"
ORDER = ("address", "domain", "unavailable", "ssl", "threats", "robots", "sitemap", "sitemap_robots", "sitemap_errors",
         "pages", "dns", "blog_link", "slow", "card", "region", "facts", "reviews")
DOWN = ("domain", "unavailable")  # сайт не открывается: сначала это, остальное потом


@dataclass(frozen=True)
class Ask:
    code: str
    title: str  # коротко, для сотрудника и заголовка в тексте
    why: str
    steps: tuple[str, ...]
    forward: str | None = None  # готовый текст тому, кто это сделает: клиент только пересылает
    facts: int | None = None  # сколько сведений о компании было, когда спрашивали: по нему видно ответ


class Sent(NamedTuple):
    at: datetime
    confirmed: bool  # Telegram подтвердил
    facts: int | None = None


HOSTING = "в поддержку, где размещен сайт"
MAKER = "тому, кто делал сайт, или в поддержку, где он размещен"
_WP_OPEN = (
    "Войдите в управление сайтом: это адрес сайта и /wp-admin.",
    "Откройте «Настройки», затем «Чтение».",
    "Если стоит галочка «Попросить поисковые системы не индексировать сайт», снимите ее и нажмите «Сохранить "
    "изменения».",
    "Если галочки не было, напишите нам: разберемся сами.",
)
_TILDA_OPEN = (
    "Войдите в Тильду и откройте настройки сайта, раздел «SEO».",
    "Проверьте, что сайт не закрыт от поисковых систем. Если закрыт, откройте и сохраните.",
    "Опубликуйте все страницы сайта.",
)


def _forward(to: str) -> tuple[str, ...]:
    return ("Перешлите текст ниже %s." % to, "Когда ответят, напишите нам: дальше проверим сами.")


def _build(code: str, engine: str, site: str) -> Ask | None:
    """Просьба простыми шагами под движок сайта; None: клиент здесь ничего не решает."""
    if code == "address":
        paid = () if domain_names.on_platform(site) else (
            "Если адрес тот же, а сайт не открывается, проверьте, что домен оплачен.",)
        return Ask(code, "Сайт по этому адресу не находится", "Мы не находим сайт %s. Пока адрес не открывается, мы не "
                   "можем проверить сайт." % site,
                   ("Откройте свой сайт в браузере и скопируйте адрес из адресной строки.",
                    "Пришлите нам этот адрес или впишите его сами в кабинете, в разделе «Подключения».", *paid))
    if code in ("domain", "ssl") and domain_names.on_platform(site):
        return None  # адрес конструктора (client.tilda.ws): своего домена и сертификата у клиента нет
    if code == "card":
        return Ask(code, "Компании нет в справочнике Яндекса", "Об этом сообщает сам Яндекс. В справочнике у компании "
                   "есть карточка с адресом, телефоном и услугами: по ней вас находят на картах и по запросам «рядом», "
                   "а Алиса может взять из нее ответ. Это бесплатно и займет минут двадцать.",
                   ("Откройте yandex.ru/sprav и войдите своим Яндекс ID. Найдите свою компанию или нажмите «Добавить "
                    "организацию».",
                    "Впишите услуги и цены, хотя бы «от», часы работы, телефон и сайт %s." % site,
                    "Добавьте несколько своих фотографий и сохраните. Платные услуги покупать не нужно.",
                    "Яндекс проверит сведения и может попросить подтвердить, что компания ваша.",
                    "Работаете только через интернет, без адреса и выезда? Тогда карточка по желанию."))
    if code == "region":
        return Ask(code, "Яндекс не знает, где вы работаете", "У сайта не указан регион. По нему Яндекс понимает, "
                   "людям из каких городов вас показывать. Это бесплатно и займет минут пять.",
                   ("Откройте webmaster.yandex.ru и войдите тем Яндекс ID, к которому подключен сайт.",
                    "Выберите %s и откройте раздел «Региональность»." % site,
                    "Укажите свой город или область. Работаете по всей стране: укажите «Россия».",
                    "Если попросят страницу для подтверждения, дайте ту, где написаны ваш адрес или город: обычно это "
                    "«Контакты»."))
    if code == "reviews":
        return Ask(code, "Попросите заказчиков об отзыве", "Карточка в Яндексе у вас есть. Отзывы в ней читают, когда "
                   "выбирают, к кому обратиться.",
                   ("Откройте свою карточку на Яндекс Картах или в 2ГИС, нажмите «Поделиться» и скопируйте ссылку.",
                    "Вставьте ссылку в текст ниже и отправляйте его каждому заказчику после работы, а не только "
                    "довольным.",
                    "Деньги, скидку или подарок за отзыв не предлагайте и сами отзывы не пишите: это запрещено."),
                   "Спасибо, что выбрали нас! Напишите, пожалуйста, честный отзыв: что понравилось и что стоит "
                   "исправить. Это пара минут: (вставьте ссылку)")
    if code == "sitemap":
        title = "На сайте нет карты сайта"
        why = "Это список страниц для поисковиков. Без него новые страницы дольше попадают в поиск."
        if engine in ("wordpress", "tilda"):
            return Ask(code, title, why, _WP_OPEN if engine == "wordpress" else _TILDA_OPEN)
        return Ask(code, title, why, _forward(MAKER),
                   "Здравствуйте! На сайте %s нет карты сайта. Сделайте, пожалуйста, файл sitemap.xml со всеми "
                   "страницами, чтобы он обновлялся сам, и укажите его адрес в robots.txt строкой Sitemap." % site)
    if code == "sitemap_errors":
        title, why = "В карте сайта ошибки", ("Карта сайта это список страниц для поисковиков. Яндекс нашел в ней "
                                              "ошибки и может не увидеть часть страниц.")
        if engine == "tilda":
            return Ask(code, title, why, ("Войдите в Тильду.", "Опубликуйте все страницы сайта: карта соберется "
                                                               "заново."))
        return Ask(code, title, why, _forward(MAKER),
                   "Здравствуйте! Яндекс Вебмастер сообщает об ошибках в карте сайта %s. Проверьте, пожалуйста, файл "
                   "sitemap.xml: в нем должны быть только открывающиеся страницы этого сайта." % site)
    if code == "robots":
        title, why = "Сайт закрыт от Яндекса", "В настройках сайта стоит запрет для Яндекса, поэтому в поиске его нет."
        if engine == "tilda":
            return Ask(code, title, why, _TILDA_OPEN)
        text = ("Здравствуйте! Файл robots.txt на сайте %s запрещает Яндексу обходить сайт. Уберите, пожалуйста, этот "
                "запрет." % site)
        # и у WordPress: галочка «не индексировать» в нынешних версиях robots.txt не меняет, снять ее мало
        return Ask(code, title, why, _forward(MAKER), text)
    if code == "domain":
        return Ask(code, "Яндекс не находит домен сайта", "Пока домен не работает, сайт не открывается ни у людей, ни "
                   "у поисковиков.",
                   ("Войдите в личный кабинет, где покупали домен.", "Проверьте, что домен оплачен. Если срок вышел, "
                    "продлите.", "Если оплачен, перешлите текст ниже в поддержку этого кабинета."),
                   "Здравствуйте! Яндекс не может найти сервер по имени %s. Проверьте, пожалуйста, записи DNS этого "
                   "домена." % site)
    if code == "unavailable":
        return Ask(code, "Сайт не открывается у Яндекса", "Яндекс приходил и получил ошибку. Если так будет дальше, "
                   "страницы пропадут из поиска.",
                   ("Проверьте, что хостинг сайта оплачен.", "Если оплачен, перешлите текст ниже %s." % HOSTING),
                   "Здравствуйте! Робот Яндекса не может открыть сайт %s: сервер не отвечает или отдает ошибку. "
                   "Проверьте, пожалуйста, что сервер работает и не блокирует робота Яндекса." % site)
    if code == "ssl":
        return Ask(code, "Проблема с сертификатом сайта", "Сертификат отвечает за значок безопасного соединения. С "
                   "неверным или просроченным браузер пугает посетителей предупреждением.", _forward(HOSTING),
                   "Здравствуйте! У сайта %s неверный или просроченный сертификат HTTPS. Выпустите, пожалуйста, новый "
                   "и включите автоматическое продление." % site)
    if code == "threats":
        return Ask(code, "Яндекс видит угрозу на сайте", "Яндекс сообщает о нарушении или вредоносном коде. Он может "
                   "предупреждать посетителей и убрать сайт из поиска.", _forward(MAKER),
                   "Здравствуйте! Яндекс сообщает о нарушении или угрозе безопасности на сайте %s. Проверьте, "
                   "пожалуйста, сайт на вирусы и посторонний код, удалите найденное и напишите, что исправили." % site)
    if engine == "tilda":  # серверами Тильды клиент не управляет
        return None
    if code == "pages":
        return Ask(code, "Часть страниц сайта отвечает ошибкой", "Яндекс приходил на эти страницы и получил ошибку "
                   "сервера. Если так будет дальше, они пропадут из поиска.", _forward(MAKER),
                   "Здравствуйте! Часть страниц сайта %s отвечает роботу Яндекса ошибкой сервера (5xx). Посмотрите, "
                   "пожалуйста, журнал ошибок сервера и устраните причину." % site)
    if code == "slow":
        return Ask(code, "Сайт медленно отвечает", "Яндекс долго ждет ответа и из-за этого обходит меньше страниц.",
                   _forward(HOSTING),
                   "Здравствуйте! Сервер сайта %s долго отвечает роботу Яндекса. Проверьте, пожалуйста, нагрузку и "
                   "скорость ответа и подскажите, что поможет." % site)
    return None


def _sitemap_robots(engine: str, site: str, address: str) -> Ask | None:
    """Строка Sitemap в robots.txt. Сами ее не впишем: в WordPress плагин robots.txt не правит, в репозитории пишем
    только согласованные статьи и страницы. Тильда собирает robots.txt сама, клиент его не правит."""
    if engine == "tilda":
        return None
    line = "Sitemap: %s" % address
    title, why = "Яндекс не принимает карту сайта", (
        "Карта сайта это список страниц для поисковиков. Яндекс не принимает ее от нас, но сможет найти сам, "
        "если ее адрес "
        "записан в служебном файле сайта robots.txt.")
    text = ("Здравствуйте! Добавьте, пожалуйста, в файл robots.txt сайта %s отдельную строку «%s» (без кавычек). "
            "Другие строки ради этого не меняйте. Если файла нет, создайте его с этой строкой." % (site, line))
    check = "Проверить можно так: откройте %s/robots.txt, там должна быть эта строка." % site
    other = ("Перешлите текст ниже тому, кто делал или ведет сайт.", check)
    if engine == "bitrix":
        return Ask("sitemap_robots", title, why, (
            "Войдите на сайт администратором и откройте «Маркетинг», «Поисковая оптимизация», «Настройка robots.txt».",
            "Добавьте строку %s и сохраните." % line, check,
            "Не получается? Перешлите текст ниже тому, кто ведет сайт."), text)
    if engine == "wordpress":
        return Ask("sitemap_robots", title, why, (
            "Если на сайте стоит Yoast SEO: в управлении сайтом откройте «Yoast SEO», «Инструменты», «Редактор файлов» "
            "и добавьте в robots.txt строку %s" % line, check,
            "Такого раздела нет? Перешлите текст ниже тому, кто ведет сайт."), text)
    return Ask("sitemap_robots", title, why, other, text)


def _refused_sitemaps(db: Session, sites: dict, at: datetime) -> dict:
    """{клиент: адрес карты}, которую Яндекс не принял две попытки подряд по своей вине (yandex_unavailable), а в
    robots.txt и в списках Вебмастера ее при последней попытке не было. Обе попытки по этому сайту и этой карте, между
    ними Вебмастер ее не узнавал."""
    rows = db.execute(select(WmSync.client_id, WmSync.host_id, WmSync.sitemap_url).where(
        WmSync.client_id.in_(list(sites)), WmSync.updated_at >= at - FRESH, WmSync.read_status == "ok",
        WmSync.submit_status == "yandex_unavailable"))
    maps = {cid: (url, webmaster_sitemap.map_key(host, url)) for cid, host, url in rows
            if url and host == sites[cid].webmaster_host_id}
    if not maps:
        return {}
    last: dict = defaultdict(list)
    for cid, detail in db.execute(select(AuditLog.client_id, AuditLog.detail).where(
            AuditLog.client_id.in_(list(maps)), AuditLog.action.in_((SUBMIT, KNOWN)),
            AuditLog.created_at >= at - FRESH).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())):
        last[cid].append(detail)
    return {cid: url for cid, (url, key) in maps.items()
            if len(last[cid]) >= 2 and all(
                d.get("result") == "yandex_unavailable" and d.get("map") == key for d in last[cid][:2])
            and last[cid][0].get("robots") is False and last[cid][0].get("listed") is False}


def _facts(facts: facts_need.Facts, need: int | None) -> Ask:
    return Ask(FACTS, "Факты о вашей работе для статей", "Статья с вашими цифрами и случаями полезнее читателю, "
               "чем общие слова, какие есть у всех. Таких фактов о вас у нас пока мало. Ответьте одним сообщением "
               "или голосом своему менеджеру, коротко и своими словами.",
               (*facts_need.questions(facts, need),
                "Чего не знаете, пропустите. Имена, телефоны и адреса заказчиков не пишите."), facts=facts.have)


def _dns(data: dict) -> Ask | None:
    """Запись домена для блога: те же записи и помехи, что видит клиент на странице по ссылке (access_site)."""
    if data["status"] != "pending":
        return None
    steps = ["Войдите в личный кабинет, где покупали домен, и откройте записи DNS.", *data.get("fix", ())]
    for r in data["records"]:
        steps.append("%s: тип %s, имя %s, значение %s" % (
            "Нужная запись" if data.get("fix") else "Добавьте запись", r["type"], r["short"], r["value"]))
    steps += ["Сохраните. Дальше проверим сами, это до суток."]
    return Ask("dns", "Нужна запись домена для блога", "Статьи будут выходить на %s. Чтобы адрес заработал, в "
               "настройках домена нужна запись, а доступ к ним только у вас." % data["name"], tuple(steps),
               None)


def _blog_link(engine: str, site: str, host: str) -> Ask:
    """Ссылка «Блог» на сайте: правка меню, до него у нас доступа нет."""
    address = "https://%s" % domain_names.shown_host(host)
    title, why = "На сайте нет ссылки на ваш блог", (
        "Ваши статьи выходят на %s, а на главной странице сайта мы не нашли туда ссылки. По ней блог находят и "
        "посетители, и поисковики." % address)
    last = "Место в меню не нашлось? Подойдет и ссылка внизу главной страницы. Уже стоит? Напишите нам."
    if engine == "tilda":
        return Ask("blog_link", title, why, (
            "Войдите в Тильду и откройте страницу, на которой стоит меню сайта (шапка).",
            "У блока с меню нажмите «Контент» и добавьте пункт «Блог» со ссылкой %s" % address,
            "Сохраните и опубликуйте все страницы сайта.", last))
    text = ("Здравствуйте! Добавьте, пожалуйста, в меню сайта %s пункт «Блог» с обычной ссылкой на %s (без nofollow). "
            "Если в меню нет места, подойдет ссылка внизу главной страницы." % (site, address))
    if engine == "bitrix":
        return Ask("blog_link", title, why, (
            "Войдите на сайт администратором и включите «Режим правки».",
            "Наведите мышь на меню, откройте правку его пунктов и добавьте пункт «Блог» со ссылкой %s" % address,
            last, "Не получается? Перешлите текст ниже тому, кто ведет сайт."), text)
    return Ask("blog_link", title, why, ("Перешлите текст ниже тому, кто делал или ведет сайт.", last), text)


def _no_blog_link(db: Session, sites: dict, at: datetime) -> dict:
    """{клиент: имя блога}, на который главная не ведет: свежая проверка нынешнего сайта и нынешнего блога."""
    rows = db.execute(select(PageCheck.client_id, PageCheck.subject, PageCheck.blog_host).where(
        PageCheck.client_id.in_(list(sites)), PageCheck.blog_linked.is_(False), PageCheck.run_at >= at - FRESH)).all()
    hosts = {cid: host for cid, subject, host in rows if subject == host_of(sites[cid].url)}
    with client_rows.reading(db, hosts, Site, WpCredential, RepoAccess, ClientBlog):
        return {cid: host for cid, host in hosts.items() if blog_link.open_host(db, cid) == host}


def _sent(db: Session, ids: list, moment: datetime) -> dict:
    """{клиент: {код: Sent}}. Без отказов: их можно сразу повторить. Вопросы о фактах помним без срока: они ждут
    ответа."""
    rows = db.execute(select(AuditLog.client_id, AuditLog.action, AuditLog.detail, AuditLog.created_at).where(
        AuditLog.client_id.in_(ids), AuditLog.action.in_((SEND, RESULT))).order_by(
            AuditLog.created_at, AuditLog.id)).all()
    results = {d.get("attempt"): d.get("result") for _, action, d, _ in rows if action == RESULT}
    out: dict = defaultdict(dict)
    for cid, action, detail, at in rows:
        result = results.get(detail.get("attempt"))
        if action == SEND and result != "refused":
            out[cid].update({c: Sent(at, result == "sent", detail.get("facts") if c == FACTS else None)
                             for c in detail.get("codes", ()) if c == FACTS or at >= moment - REMEMBER})
    return out


def _answered(sent: Sent, have: int, last_set: datetime | None) -> bool:
    """После вопросов сведений стало больше или загружен новый набор тем: можно спросить снова."""
    return (sent.facts is not None and have > sent.facts) or (last_set is not None and last_set > sent.at)


def _recent(code: str, sent: Sent | None, at: datetime, have: int | None = None,
            last_set: datetime | None = None) -> bool:
    """Отправили недавно: не подсвечиваем и в просмотре не отмечаем заранее. have: сведений о компании сейчас."""
    if sent is None:
        return False
    if not sent.confirmed:
        return sent.at >= at - UNSURE
    if code == FACTS:
        return not _answered(sent, have or 0, last_set)
    return sent.at >= at - (REMEMBER if code in ONCE else AGAIN)


def waits_answer(db: Session, client_id, asks: list[Ask], at: datetime) -> bool:
    """Вопросы о фактах среди выбранного клиент уже получил и еще не ответил."""
    ask = next((a for a in asks if a.code == FACTS), None)
    sent = _sent(db, [client_id], at).get(client_id, {}).get(FACTS) if ask else None
    return ask is not None and _recent(FACTS, sent, at, ask.facts, facts_need.last_sets(db, [client_id]).get(client_id))


def facts_line(db: Session, client_id, at: datetime | None = None) -> dict | None:
    """Строка карточки для сотрудника: на сколько статей хватит фактов и что спросить. None: хватает, анкету еще не
    подтвердили, тарифа нет или клиент остановлен (ему не пишем). asked_at: клиента уже спросили, ждем ответа."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if site is None or service_hold.is_held(db, client_id):
        return None
    facts = facts_need.confirmed(db, {client_id: site}).get(client_id)
    need = facts_need.short(db, client_id, facts) if facts is not None else None
    if facts is None or need is None:
        return None
    at = at or now()
    sent = _sent(db, [client_id], at).get(client_id, {}).get(FACTS)
    waits = _recent(FACTS, sent, at, facts.have, facts_need.last_sets(db, [client_id]).get(client_id))
    return {"enough": facts.enough, "need": need, "wait": facts.wait,
            "questions": list(facts_need.questions(facts, need)), "asked_at": sent.at.isoformat() if waits else None}


def _facts_asks(db: Session, sites: dict, quiet) -> dict:
    """{клиент: просьба}: сведений не хватит на следующий набор тем, а сайт прочитан и находки разобраны. Без тарифа
    считать не от чего: спрашиваем, только если опыта и фактов в анкете нет совсем. quiet(клиент, число сведений): уже
    спросили, потребность не считаем (это несколько запросов на клиента)."""
    out = {}
    for cid, facts in facts_need.confirmed(db, sites).items():
        if facts.wait is not None or quiet(cid, facts.have):
            continue
        need = facts_need.short(db, cid, facts)
        if need is not None or not facts.own and not facts_need.has_tariff(db, cid):
            out[cid] = _facts(facts, need)
    return out


def _advice(items: dict | None) -> set:
    """Советы Яндекса из снимка Вебмастера. UNDEFINED (сам не знает) не значит ни «нет», ни «есть»; об отзыве просим,
    только когда Яндекс прямо говорит, что организация в справочнике."""
    state = {r["code"]: r.get("state") for r in (items or {}).get("problems") or []}
    out = {ask for code, ask in ((CARD, "card"), (REGION, "region")) if state.get(code) == "PRESENT"}
    return out | {"reviews"} if state.get(CARD) == "ABSENT" else out


def found(db: Session, ids: list, at: datetime | None = None, quiet=lambda *_: False) -> dict:
    """{клиент: [просьбы по важности]}. Число запросов от числа клиентов не зависит, кроме блогов без записи домена или
    ссылки с сайта и клиентов, которым не хватает фактов (_facts_asks, quiet)."""
    at = at or now()
    sites = {s.client_id: s for s in db.scalars(select(Site).where(
        Site.client_id.in_(ids), service_hold.not_held(Site.client_id, now=at)))}
    codes: dict = defaultdict(set)
    first: dict = {}
    missing_map = set()
    for r in db.scalars(select(SearchProblem).where(
            SearchProblem.client_id.in_(list(sites)), SearchProblem.engine == search_problems.YANDEX,
            SearchProblem.resolved_at.is_(None), SearchProblem.last_seen >= at - FRESH)):
        if r.subject != sites[r.client_id].webmaster_host_id:
            continue
        if r.code == "NO_SITEMAPS":
            missing_map.add(r.client_id)
        elif r.code in YANDEX:
            code = YANDEX[r.code]
            codes[r.client_id].add(code)
            first[r.client_id, code] = max(r.first_seen, first.get((r.client_id, code), r.first_seen))
    # Яндекс молчит о карте, хотя снимок свежий: карта у него есть, пусть мы ее по обычным адресам и не нашли
    checked = {(c, h): items for c, h, items in db.execute(select(
        WmSnapshot.client_id, WmSnapshot.host_id, WmSnapshot.items).where(
        WmSnapshot.client_id.in_(list(sites)), WmSnapshot.kind == "diagnostics", WmSnapshot.items.is_not(None),
        WmSnapshot.fetched_at >= at - search_problems.FRESH))}
    for (cid, host), items in checked.items():
        if host == sites[cid].webmaster_host_id:
            codes[cid] |= _advice(items)
    for cid, host, status in db.execute(select(WmSync.client_id, WmSync.host_id, WmSync.read_status).where(
            WmSync.client_id.in_(list(sites)), WmSync.updated_at >= at - FRESH)):
        # карту прочитали (ok): клиента не просим, в Вебмастер отправляем сами (webmaster_collect)
        if (status in ("not_found", "empty") and host == sites[cid].webmaster_host_id
                and (cid in missing_map or (cid, host) not in checked)):
            codes[cid].add("sitemap")
    # наша проверка не нашла сайт по сохраненному адресу; о домене от Яндекса уже просим отдельно
    for row in db.scalars(select(SitePlan).where(  # планы с текстом страниц тяжелые: берем только ненайденные
            SitePlan.client_id.in_(list(sites)),
            SitePlan.result["reason"].as_string().startswith(site_probe.DNS_MISSING))):
        if "domain" not in codes[row.client_id] and site_plan_service.address_missing(db, row, sites[row.client_id]):
            codes[row.client_id].add("address")
            codes[row.client_id] -= {"card", "region"}  # в них просим вписать адрес сайта: сначала верный
    # сайт недавно открылся у нас, уже после жалобы Яндекса: скорее всего починили, ждем нового обхода
    for cid, host, result, seen in db.execute(select(
            SiteProbe.client_id, SiteProbe.host, SiteProbe.result, SiteProbe.result_at).where(
            SiteProbe.client_id.in_([c for c, x in codes.items() if x & set(DOWN)]),
            SiteProbe.result_at >= at - OPENED)):
        if (result or {}).get("status") == "ok" and host_of(host) == host_of(sites[cid].url):
            codes[cid] -= {c for c in DOWN if (cid, c) in first and seen > first[cid, c]}
    facts = _facts_asks(db, sites, quiet)
    out: dict = {cid: [] for cid in ids}
    blogs = set(db.scalars(select(ClientBlog.client_id).where(
        ClientBlog.client_id.in_(list(sites)), ClientBlog.enabled,
        or_(ClientBlog.verified_at.is_(None), ClientBlog.dns_status.is_distinct_from("ok")))))
    unlinked = _no_blog_link(db, sites, at)
    refused = _refused_sitemaps(db, sites, at)
    for cid, site in sites.items():
        name = site_name(site)
        if "robots" in codes[cid] and site.engine == "tilda":  # шаги те же, и карта появится сама
            codes[cid].discard("sitemap")
        asks = {c: _build(c, site.engine, name) for c in codes[cid]}
        if cid in refused and not domain_names.on_platform(name):
            asks["sitemap_robots"] = _sitemap_robots(site.engine, name, refused[cid])
        if cid in facts:
            asks[FACTS] = facts[cid]
        if cid in blogs and (data := access_site._dns(db, cid, {})) is not None:
            asks["dns"] = _dns(data)
        if cid in unlinked and cid not in blogs:  # сначала запись домена: без нее ссылка никуда не приведет
            asks["blog_link"] = _blog_link(site.engine, name, unlinked[cid])
        out[cid] = [asks[c] for c in ORDER if asks.get(c) is not None]
    return out


def briefly(db: Session, ids: list, at: datetime | None = None) -> dict:
    """Для строк списка: что пора отправить, {клиент: [{code, title}]}. Отправленное меньше AGAIN назад не повторяем.
    Просьба об отзыве, в отличие от остальных, исправленной не бывает: без группы, куда ее отправить, она висела бы
    всегда."""
    at = at or now()
    sent, sets = _sent(db, ids, at), facts_need.last_sets(db, ids)
    asks = found(db, ids, at, lambda cid, have: _recent(FACTS, sent.get(cid, {}).get(FACTS), at, have, sets.get(cid)))
    grouped = set(db.scalars(select(NotifyChat.client_id).where(
        NotifyChat.client_id.in_(ids), NotifyChat.status != "unlinked", NotifyChat.chat_type.in_(GROUPS))))
    return {cid: [{"code": a.code, "title": a.title} for a in some
                  if not _recent(a.code, sent.get(cid, {}).get(a.code), at, a.facts, sets.get(cid))
                  and (a.code != "reviews" or cid in grouped)]
            for cid, some in asks.items()}


# ---------- текст ----------

HEAD = "Нужна ваша помощь с сайтом %s"
INTRO = "Почти все по продвижению мы делаем сами. Здесь без вас не обойтись:"
OUTRO = "Непонятно или некому сделать? Напишите нам, поможем. Больше от вас ничего не нужно."


def message(site: str, asks: list[Ask]) -> tg_format.Alert:
    """Одно сообщение на все выбранное: простой текст (его же копируют) и оформленный."""
    esc = tg_format.esc
    plain, rich = [HEAD % site, INTRO], ["<h3>%s</h3><p>%s</p>" % (esc(HEAD % site), esc(INTRO))]
    for a in asks:
        steps = ["%d. %s" % (n, x) for n, x in enumerate(a.steps, 1)]
        plain += ["", a.title, a.why, *steps]
        rich.append("<h4>%s</h4><p>%s</p>%s" % (esc(a.title), esc(a.why), "".join("<p>%s</p>" % esc(x) for x in steps)))
        if a.forward:
            plain += ["Текст для пересылки:", a.forward]
            rich.append("<p><b>Текст для пересылки:</b></p><p>%s</p>" % esc(a.forward))
    return tg_format.Alert("\n".join([*plain, "", OUTRO]), "".join(rich) + "<footer>%s</footer>" % esc(OUTRO))


def site_name(site: Site | None) -> str:
    return domain_names.shown_host(host_of(site.url)) if site is not None else ""


def version(site: str, asks: list[Ask]) -> str:
    """Отпечаток всего показанного: отправить и скачать можно только то, что человек видел."""
    return hashlib.sha256(str(message(site, asks)).encode("utf-8")).hexdigest()[:16]


class Changed(Exception):
    """Состав или текст просьб уже другой: сначала показать новое."""


def pick(db: Session, client_id, codes: list[str], seen: str, at: datetime) -> tuple[str, list[Ask]]:
    asks = found(db, [client_id], at)[client_id]
    site = site_name(db.scalar(select(Site).where(Site.client_id == client_id)))
    chosen = [a for a in asks if a.code in codes]
    if not chosen or len(chosen) != len(set(codes)) or version(site, asks) != seen:
        raise Changed
    return site, chosen


def view(db: Session, client_id, at: datetime | None = None) -> dict:
    at = at or now()
    asks = found(db, [client_id], at)[client_id]
    site = site_name(db.scalar(select(Site).where(Site.client_id == client_id)))
    sent, last_set = _sent(db, [client_id], at).get(client_id, {}), facts_need.last_sets(db, [client_id]).get(client_id)
    return {"site": site, "head": HEAD % site, "intro": INTRO, "outro": OUTRO, "version": version(site, asks),
            "nothing": None if asks else _nothing(db, client_id, at),
            "items": [{"code": a.code, "title": a.title, "why": a.why, "steps": list(a.steps), "forward": a.forward,
                       "sent_at": sent[a.code].at.isoformat() if a.code in sent else None,
                       "confirmed": a.code in sent and sent[a.code].confirmed,
                       "recent": _recent(a.code, sent.get(a.code), at, a.facts, last_set)} for a in asks]}


def _nothing(db: Session, client_id, at: datetime) -> str:
    """Почему просьб нет: held (сайт остановлен), no_data (Яндекс сайт еще не проверял), ok."""
    if service_hold.is_held(db, client_id, now=at):
        return "held"
    host = db.scalar(select(Site.webmaster_host_id).where(Site.client_id == client_id))
    fresh = host is not None and db.scalar(select(WmSnapshot.client_id).where(
        WmSnapshot.client_id == client_id, WmSnapshot.host_id == host, WmSnapshot.kind == "diagnostics",
        WmSnapshot.items.is_not(None), WmSnapshot.fetched_at >= at - search_problems.FRESH).limit(1)) is not None
    return "ok" if fresh else "no_data"


def pdf(site: str, asks: list[Ask]) -> bytes:
    """Тот же текст, что в сообщении, страницей A4."""
    parts = [(a.title, [a.why, *("%d. %s" % (n, x) for n, x in enumerate(a.steps, 1)),
                        *(["Текст для пересылки:"] if a.forward else [])], a.forward) for a in asks]
    return audit_pdf.letter(HEAD % site, INTRO, parts, OUTRO)
