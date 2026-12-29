"""Репозиторий сайта на GitHub по ссылке сотрудника: шаг страницы /access-link и его маршруты (Issue #1469,
docs/GITHUB-APP.md, раздел 3а).

Клиент с самописным сайтом ставит приложение Echo AI в GitHub без входа в кабинет. Права, проверка доступа, один клиент
на репозиторий и автослияние те же, что у кабинета (`github_app_routes`, `repo_access.connect_app`). Отличия:
- state привязан к приглашению и к этому браузеру (своя cookie), сеанс кабинета не читается;
- репозиторий обязан сам называть адрес сайта, на который выписана ссылка (`publishing/repo_link`): чужой или ошибочно
  выбранный не подключается;
- работающий доступ ссылка не заменяет, отключенный в кабинете после ее выпуска не возвращает;
- согласие дает клиент: текст полный, в журнале отметка by_link без имени сотрудника.
Вид статей на сайте (формат) подтверждает потом сотрудник или команда Echo AI: до этого в репозиторий ничего не уходит.
"""
import logging
import re
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr
from sqlalchemy.orm import Session

from echo_api import access_invites as invites
from echo_api import attempts, blog, repo_notice, repo_suggest, service_hold, site_check, site_setup
from echo_api import auth_service as svc
from echo_api import github_app as app_gh
from echo_api import github_app_routes as flow
from echo_api import repo_access as ra
from echo_api import wp_credentials as wpc
from echo_api import yandex_oauth as y
from echo_api.access_site import _error, _open
from echo_api.auth_routes import _peek_ref, nonce_cookie, put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.publishing.live import place_conflict

log = logging.getLogger("echo_api.access")
subrouter = APIRouter(prefix="/access-link/github")
REF_PREFIX = "ghlink|"
COOKIE = "echo_github_link"  # nonce и копия state: GitHub возвращает не всегда с ним (заявка владельцу, «Configure»)
CHOICE_COOKIE = "echo_github_link_choice"
CHOICE_PATH = "/access-link/github"
# у каждой ссылки свои cookie (`nonce_cookie`): имя этой, а не CHOICE_COOKIE
_KEPT_NAME = re.compile(re.escape(COOKIE) + r"_[0-9a-f]{32}\Z")

# Согласие клиента на странице по ссылке, версия `repo_access.LINK_CONSENT_VERSION`: правка текста требует новой версии
# (хеш в test_access_github). Пункты кабинета (web/src/repoAccess.ts, APP_CONSENT_RISKS) повторены дословно, кроме
# второго (здесь еще сверяем, что репозиторий от этого сайта: `repo_link`), шестого (выключает правку страниц
# сотрудник) и восьмого (кабинета у человека нет, слияние выключает сотрудник, а отключенное подключение возвращает
# новая ссылка).
CONSENT_RISKS = (
    "Приложение Echo AI («Echo-AI-clients») получает доступ только к тем репозиториям, которые вы выберете на GitHub. "
    "Права: чтение и запись файлов (Contents), запросы на слияние (Pull requests, чтение и запись), чтение итогов "
    "проверок сборки и статусов коммитов. Больше ничего: менять файлы автоматизации в .github/workflows приложение не "
    "может.",
    "Мы пользуемся доступом так: читаем список файлов репозитория, package.json, настройки коллекций и сборки, папку "
    "статей и образцы страниц (по образцам только названия полей), создаем ветки echo/… с коммитами и открываем "
    "запросы на слияние. Еще читаем места, где сайт называет свой адрес: поле Website репозитория, CNAME, "
    ".echo-ai.json, robots.txt, карту сайта, главную страницу и общий шаблон страниц. Это нужно, чтобы убедиться, "
    "что репозиторий от этого сайта. Содержимое этих файлов мы не храним, кроме настроек статей из .echo-ai.json. "
    "В основную ветку по этому согласию попадают только наши запросы: со статьями и с правками вышедших страниц, об "
    "этом ниже.",
    "Статьи выходят сами, это включается вместе с подключением: не раньше чем через час после открытия запроса со "
    "статьей и не раньше чем через час после подключения Echo AI сам сольет запрос в основную ветку от имени "
    "приложения (echo-ai-clients[bot]). Это касается и наших запросов со статьями, которые уже открыты. За это время "
    "вы можете посмотреть запрос, поправить или закрыть его. Если сборка сайта запускается при слиянии, статья выйдет "
    "на сайт без вашего участия.",
    "Сливаем только свой запрос без чужих правок: в нем одни наши коммиты и ровно один файл статьи с тем текстом, "
    "который записали мы. Если вы добавили в запрос свой коммит или мы сняли либо изменили статью, пока запрос открыт, "
    "сливать будете вы.",
    "Вместе с подключением включается и правка вышедших страниц раздела статей, в том числе опубликованных не "
    "нами. Заголовок и описание слабых страниц Echo AI меняет сам: Google показывает такую страницу в среднем не "
    "ниже десятого места, а нажимают на нее мало. Для выбора и сравнения берем показы, клики и место страниц из "
    "вашего подключения Google, если в «Аналитике» включена проверка страниц. Новый текст пишет нейросеть по "
    "тексту самой страницы, числа Google ей не передаем. Не больше трех страниц в сутки, примерно через пять "
    "недель сравниваем числа и возвращаем прежнее, если они доказали, что стало хуже, и файл после нас не меняли. "
    "При малом числе показов вывода не делаем.",
    "Ссылки между страницами этого же сайта и остальные правки делаем с согласия сотрудника Echo AI. Страницы для "
    "ссылок подбираем среди тех, что уже есть в Google по данным вашего подключения. Сотрудник видит эти страницы, "
    "есть ли страница в Google и какие страницы мы изменили сами. Для правок мы читаем файлы страниц раздела "
    "статей и их историю. Запрос с правкой сливаем сами, не выжидая часа, по тем же правилам основной ветки. Не "
    "хотите таких правок: напишите тому, кто прислал ссылку: вернут прежнее и выключат. Выключенные сами не "
    "включатся, и после повторного подключения тоже.",
    "Правила основной ветки (Rulesets) с обязательными проверками сборки или с обязательным запросом на слияние без "
    "обязательного одобрения нам не мешают, если приложению Echo AI не разрешено их обходить: тогда GitHub сам не даст "
    "слить запрос, пока проверки не пройдут. Если у основной ветки действуют классическая защита (Branch protection), "
    "другие правила, обязательное одобрение или приложению разрешено обходить правила, мы не сливаем вовсе: такие "
    "запросы сливаете вы. Исключение: в закрытом репозитории на бесплатном тарифе GitHub защиту и правила не "
    "применяет, даже если вы их настроили, поэтому там запрос со статьей мы сольем сами. Если GitHub считает запрос "
    "не готовым к слиянию (например, проверки еще идут или упали) или "
    "отказывает, после трех отказов по одной статье мы перестаем пробовать, а наша команда получает оповещение.",
    "Хотите смотреть и сливать каждую статью сами: напишите тому, кто прислал ссылку, он выключит автоматическое "
    "слияние. Сделать это можно в любой момент, и закрыть любой наш запрос вы тоже можете сами. Если доступ пропал и "
    "вы возвращаете его по ссылке, прежний выбор сохраняется: выключенное слияние не включится. Если подключение "
    "отключили в нашем кабинете и вы подключаете репозиторий заново, слияние снова включено.",
    "Коммиты и запросы на слияние показываются от имени приложения echo-ai-clients[bot], а не от вашего имени. GitHub "
    "покажет, что их сделал Echo AI, и вы можете одобрить такой запрос сами.",
    "Мы пушим в отдельные ветки echo/…, и это запускает вашу сборку (CI) на этих ветках. Если сборка вашего сайта "
    "выкладывает его при пуше в любую ветку, статья выйдет до слияния: ограничьте сборку основной веткой.",
    "Если поля статьи не подойдут схеме вашего сайта, сборка может упасть уже после слияния: статья останется в "
    "«Слито, ждем выкладку сайта». Через 48 часов без страницы об этом узнает наша команда, а через 7 суток статья "
    "будет отмечена «не вышла». Сообщения вам мы при этом не отправляем: следите за сборкой сайта сами.",
    "Убрать репозиторий или удалить приложение можно в любой момент на GitHub: страница приложения, «Configure». После "
    "этого публикация останавливается, а уже открытые запросы на слияние и ветки echo/… остаются в вашем репозитории.",
)
CONSENT_LABEL = (
    "Разрешаю приложению Echo AI читать файлы выбранного мной репозитория, создавать в нем ветки echo/… и "
    "открывать запросы на слияние со статьями и с правками вышедших страниц, а также сливать эти запросы в "
    "основную ветку: со статьями не раньше чем через час после открытия запроса и после подключения, с правками "
    "страниц сразу. Прекратить это я могу в любой момент: через того, кто прислал ссылку, или убрав приложение на "
    "GitHub.")


class Secret(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=32, max_length=80)


class Start(Secret):
    consent: StrictBool
    consent_version: StrictStr = Field(max_length=32)
    mode: StrictStr = Field(default="install", max_length=16)


class Choose(Secret):
    installation_id: StrictInt
    repository_id: StrictInt


# ---- кому показывать и что сейчас с шагом ----------------------------------------------------------------------------

def _offer(db: Session, client_id) -> str | None:
    """Нужен ли шаг: main (сайт собирают из репозитория, без шага статьям некуда выходить), maybe (движок не узнали:
    спрашиваем, лежит ли сайт на GitHub, и никого не держим), None (WordPress, Тильда, Битрикс, другой способ уже
    выбран, сайт еще не осмотрен)."""
    site = ra.site_of(db, client_id)
    if site is None or not app_gh.configured() or not ra.site_host(db, client_id):
        return None
    row, found_blog, wp = ra.get(db, client_id), blog.get(db, client_id), wpc.get(db, client_id)
    if (place_conflict(site.blog_place, "repo") or site.tilda_project_id or wp is not None and wp.status == "active"
            or found_blog is not None and found_blog.enabled and site.blog_place != "path"):
        return None
    probe = site_check.last(db, client_id)
    if probe is None or site_setup.host_of(probe.get("url")) != site_setup.host_of(site.url):
        probe = {}
    channel = site_setup.channel_of(db, client_id, site, probe)
    if channel in ("repo", "static") or channel == "other" and row is not None and row.status == "needs_action":
        return "main"
    if channel != "other" or site.engine == "unknown" and probe.get("status") != "ok":
        return None  # сайт могли собрать и на WordPress: пока не посмотрели, про GitHub не спрашиваем
    return "maybe"


def _now_at(row, link: dict) -> tuple[str, str | None]:
    """(состояние шага, причина). Подключен ли репозиторий, решает доступ, а не отметка ссылки."""
    if row is not None and row.status == "active":
        return "connected", None
    if (row is not None and row.status == "revoked" and row.revoked_at is not None and link["created_at"] is not None
            and row.revoked_at > link["created_at"]):
        return "off", None  # отключили в кабинете уже после выпуска ссылки: сама ссылка доступ не возвращает
    lost = row is not None and row.status == "needs_action"
    mark = link["repo"]
    # отметка старше подключения, которое потом пропало, о нем не знает: клиент пропустил, подключили в кабинете
    if mark is not None and not (lost and row.consented_at is not None and mark["at"] <= row.consented_at):
        return mark["status"], mark["reason"]
    if lost:
        return "lost", row.reason
    return "pending", None


def page_state(db: Session, client_id, link: dict) -> dict | None:
    """Для страницы клиента. None: шаг этому сайту не нужен или работа остановлена."""
    offer = _offer(db, client_id)
    if offer is None or service_hold.is_held(db, client_id):
        return None
    row = ra.get(db, client_id)
    status, reason = _now_at(row, link)
    # merge: статьи выходят сами, иначе запросы принимает человек; app: доступ через приложение, а не
    # ключом; ready: статьи уже есть куда класть, иначе вид статей на сайте еще подтверждает сотрудник или команда
    return {"status": status, "reason": reason, "main": offer == "main", "app_page": app_gh.page_url(),
            "ready": status == "connected" and ra.state(db, client_id) == "active",
            "merge": status == "connected" and ra.auto_merge_on(row), "app": row is None or row.method == ra.METHOD_APP}


def staff_state(db: Session, client_id, link: dict | None) -> dict:
    """Строка «Сайт на GitHub» карточки сотрудника. None: шага у клиента нет. repo: по имени видно, что клиент подключил
    не тот репозиторий. next: кто делает следующий шаг после подключения: study (кабинет изучит репозиторий, когда
    откроют экран), confirm (сотрудник подтверждает вид статей), article (в репозитории нет ни одной статьи,
    адрес проверить не на чем), team (подтверждает команда Echo AI)."""
    offer = _offer(db, client_id)
    if offer is None or service_hold.is_held(db, client_id):
        return {"github": None}
    row = ra.get(db, client_id)
    status, reason = _now_at(row, link or {"created_at": None, "repo": None})
    if (link is None or not link["active"]) and status in ("pending", "waiting", "choosing"):
        # ссылки нет, клиента никто не ждет; пропавший доступ при этом остается пропавшим
        status, reason = ("lost", row.reason) if row is not None and row.status == "needs_action" else ("missing", None)
    out = {"status": status, "reason": reason, "main": offer == "main", "repo": None, "next": None}
    if status == "connected" and row is not None:
        out["repo"] = row.repo
        out["next"] = ra.format_wait(row) if ra.state(db, client_id) == "no_format" else None
    return {"github": out}


# ---- маршруты страницы -----------------------------------------------------------------------------------------------

def _ref(invite_id, attempt: int, host: str) -> str:
    return "%s%s|%s|%d|%s" % (REF_PREFIX, invite_id, ra.LINK_CONSENT_VERSION, attempt, host)


def _parse(ref) -> tuple[str, str, int, str] | None:
    """(приглашение, версия согласия, номер попытки, хост) до проверки подписи: ее делает check_state."""
    parts = ref[len(REF_PREFIX):].split("|") if isinstance(ref, str) and ref.startswith(REF_PREFIX) else []
    attempt = attempts.number(parts[2]) if len(parts) == 4 else None
    return None if attempt is None else (parts[0], parts[1], attempt, parts[3])


def _guard(link: dict):
    """Ссылку могли отозвать, а работу остановить, пока отвечал GitHub: проверяется под блокировкой клиента в той же
    транзакции, что и сохранение. Отметка попытки больше не нужна: дальше состояние знает доступ."""
    def valid(db: Session) -> bool:
        if not invites.confirm(db, link["id"], link["client_id"]) or service_hold.is_held(db, link["client_id"]):
            return False
        invites.note_repo(db, link["id"], None)
        return True
    return valid


def _refuse(db: Session, link: dict) -> JSONResponse | None:
    """Почему шаг сейчас менять нельзя: его закончили в другом окне, отключили или он сайту больше не нужен."""
    if _offer(db, link["client_id"]) is None:
        return _error("not_offered", 409)
    status, _ = _now_at(ra.get(db, link["client_id"]), link)
    if status in ("connected", "off"):
        return _error("already_connected" if status == "connected" else "disconnected", 409)
    return None


@subrouter.post("/start")
def start(body: Start, db: Session = Depends(get_db), settings: Settings = Depends(get_settings),
          gateway: app_gh.Gateway = Depends(flow.get_app_gateway)):
    """Адрес установки приложения (install) или подтверждения уже установленного (authorize). Ответ: {url}."""
    link, refusal = _open(db, body.token)
    if link is None or refusal is not None:
        return refusal
    if body.mode not in ("install", "authorize"):
        return _error("mode", 422)
    if refusal := _refuse(db, link):
        return refusal
    if not body.consent:
        return _error("consent_required", 422)
    if body.consent_version != ra.LINK_CONSENT_VERSION:
        return _error("consent_outdated", 409)
    host = ra.site_host(db, link["client_id"])
    attempt = ra.begin_attempt(db, link["client_id"])
    try:
        state, nonce = y.make_state(y.state_key(), _ref(link["id"], attempt, host), str(link["id"]), svc.NoNonceStore())
        url = (app_gh.install_url(state) if body.mode == "install" else "%s/login/oauth/authorize?%s" % (
            app_gh.WEB, urlencode({"client_id": gateway.client_id(), "state": state})))
    except (y.OAuthError, app_gh.AppError):
        return _error("network", 503)
    invites.note_repo(db, link["id"], "waiting", attempt=attempt, start=True)
    db.commit()
    response = JSONResponse({"url": url})
    name = nonce_cookie(COOKIE, str(link["id"]))
    put_cookie(response, name, nonce + "~" + state, settings, flow.OAUTH_PATH, y.STATE_TTL)
    return response


@subrouter.post("/skip")
def skip(body: Secret, db: Session = Depends(get_db)):
    link, refusal = _open(db, body.token)
    if link is None or refusal is not None:
        return refusal
    if refusal := _refuse(db, link):
        return refusal
    invites.note_repo(db, link["id"], "skipped")
    db.commit()
    return {"github": page_state(db, link["client_id"], invites.lookup_id(db, link["id"]) or link)}


def _choice(request: Request, link: dict) -> flow.Choice | None:
    got = flow._read_choice(request.cookies.get(nonce_cookie(CHOICE_COOKIE, str(link["id"]))),  # noqa: SLF001
                            link["client_id"], str(link["id"]), version=ra.LINK_CONSENT_VERSION)
    return got if got is not None and got.items else None


@subrouter.post("/choices")
def choices(body: Secret, request: Request, db: Session = Depends(get_db)):
    """Репозитории, которые GitHub показал этому человеку при возврате. Список только в cookie его браузера."""
    link, refusal = _open(db, body.token)
    if link is None or refusal is not None:
        return refusal
    got = _choice(request, link)
    if got is None:
        return _error("no_choice", 404)
    return {"items": [c.to_json() for c in got.items], "more": got.more, "whole_account": got.whole,
            "hidden": got.hidden}


@subrouter.post("/choose")
def choose(body: Choose, request: Request, tasks: BackgroundTasks, db: Session = Depends(get_db),
           checker: ra.Checker = Depends(ra.get_checker), post: repo_notice.Post = Depends(repo_notice.get_post),
           detector: repo_suggest.Detector = Depends(repo_suggest.get_detector)):
    link, refusal = _open(db, body.token)
    if link is None or refusal is not None:
        return refusal
    if refusal := _refuse(db, link):
        return refusal
    got, cid = _choice(request, link), link["client_id"]
    picked = next((c for c in got.items if (c.installation_id, c.repository_id)
                   == (body.installation_id, body.repository_id)), None) if got is not None else None
    if got is None or picked is None:
        return _error("no_choice", 404)
    late = ra.outdated(db, cid, got.attempt, got.host)
    attempt = 0 if late else ra.begin_attempt(db, cid, after=got.attempt)
    if not attempt:
        return _error(late or "superseded", 409)
    try:
        _connect(db, checker, link, picked, attempt, got.host)
    except ra.ConnectError as e:
        db.rollback()
        invites.note_repo(db, link["id"], "choosing", e.code, attempt=got.attempt)
        db.commit()
        return _error(e.code, e.status)
    answer = {"github": page_state(db, cid, {**link, "repo": None})}
    repo_notice.tell(db, post, tasks, cid, repo_notice.CONNECTED)
    db.rollback()  # изучение после ответа идет до минуты: соединение с базой его не ждет
    tasks.add_task(repo_suggest.study, cid, link["created_by"], detector)
    response = JSONResponse(answer)
    response.delete_cookie(nonce_cookie(CHOICE_COOKIE, str(link["id"])), path=CHOICE_PATH)
    return response


def _connect(db: Session, checker: ra.Checker, link: dict, picked: app_gh.Candidate, attempt: int, host: str) -> None:
    try:
        ra.connect_app(db, checker, link["client_id"], link["created_by"], picked,
                       consent_version=ra.LINK_CONSENT_VERSION, attempt=attempt, host=host, link_valid=_guard(link))
    except ra.ConnectError as e:
        if e.code == "owner_only":  # тот, кто дал ссылку, проект больше не ведет
            raise ra.ConnectError("invalid_link", 410) from None
        raise


# ---- возврат с GitHub ------------------------------------------------------------------------------------------------

def _started(state: str) -> float:
    """Когда начата попытка из cookie: только чтобы выбрать последнюю, подпись проверит check_state."""
    try:
        return y.started_at(state).timestamp()
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, OSError):
        return 0


def _kept(request: Request) -> tuple[str, str, str]:
    """(имя cookie, nonce, state) этой попытки. GitHub вернул без state: чья это попытка, сказать некому, берем начатую
    последней из тех, что есть в браузере."""
    returned = request.query_params.get("state", "")
    if returned:
        names = [nonce_cookie(COOKIE, (_parse(_peek_ref(returned)) or ("",))[0])]
    else:
        names = [name for name in request.cookies if _KEPT_NAME.match(name)]
    found = []
    for name in names:
        nonce, _, state = request.cookies.get(name, "").partition("~")
        found.append((name, nonce, state))
    return max(found, key=lambda got: _started(got[2]), default=("", "", ""))


class _NotSpent:
    """Возврат без state доступа не дает, только отметку о заявке или отказе: одноразовый номер не гасим, чтобы
    начатое можно было закончить."""

    @staticmethod
    def consume(*_args) -> bool:
        return True


def owns(request: Request) -> bool:
    """Возврат относится к ссылке клиента, а не к кабинету. GitHub вернул без state: решает cookie, начатое в кабинете
    важнее (так было всегда)."""
    state = request.query_params.get("state")
    if state:
        return _parse(_peek_ref(state)) is not None
    return bool(_kept(request)[2]) and not flow.cabinet_started(request.cookies)


def callback(request: Request, tasks: BackgroundTasks, db: Session, settings: Settings, gateway: app_gh.Gateway,
             checker: ra.Checker, detector: repo_suggest.Detector, post: repo_notice.Post) -> RedirectResponse:
    """Возврат на страницу клиента: /access-link?github=<код>. Сеанс кабинета этого браузера не читается."""
    result = "failed"
    extra: dict = {}
    try:
        result, extra = _finish(request, db, gateway, checker)
    except Exception as e:  # noqa: BLE001 - в сообщении может быть код или адрес, в журнал только вид сбоя
        db.rollback()
        log.error("GitHub по ссылке: сбой %s", type(e).__name__)
    # письма и изучение репозитория идут уже после ответа клиенту
    if extra.get("study"):
        client_id, user_id = extra["study"]
        repo_notice.tell(db, post, tasks, client_id, repo_notice.CONNECTED)
        tasks.add_task(repo_suggest.study, client_id, user_id, detector)
    response = RedirectResponse(
        "/access-link?github=" + result, status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    if extra.get("used"):
        response.delete_cookie(extra["used"], path=flow.OAUTH_PATH)
    if extra.get("choice"):
        name, value = extra["choice"]
        put_cookie(response, name, value, settings, CHOICE_PATH, flow.CHOICE_TTL)
    return response


def _finish(request: Request, db: Session, gateway: app_gh.Gateway, checker: ra.Checker) -> tuple[str, dict]:
    query = dict(request.query_params)
    name, nonce, kept = _kept(request)
    returned = query.get("state", "")
    ref = _peek_ref(returned or kept)
    wanted = _parse(ref)
    if wanted is None:
        return "state_invalid", {}
    invite_id, version, attempt, host = wanted
    try:
        same = y.check_state(y.state_key(), returned or kept, nonce, invite_id,
                             svc.DbNonceStore(db) if returned else _NotSpent()) == ref
    except y.OAuthError:
        same = False
    if not same:
        return "state_invalid", {}
    extra: dict = {"used": name if returned else None}
    link = invites.lookup_id(db, invite_id)
    if link is None or link["created_by"] is None:
        return "invalid_link", extra

    def ended(status: str, code: str) -> tuple[str, dict]:
        db.rollback()
        invites.note_repo(db, link["id"], status, None if status == code else code, attempt=attempt)
        db.commit()
        return code, extra

    if query.get("setup_action") == "request":  # участник организации попросил ее владельца поставить приложение
        return ended("requested", "requested")
    if query.get("error") == "access_denied":
        return ended("failed", "denied")
    if query.get("setup_action") == "update" and not query.get("code"):
        return "updated", extra  # поменял установку в настройках GitHub: подключать нечего, шаг ждет дальше
    if version != ra.LINK_CONSENT_VERSION:
        return ended("failed", "consent_outdated")
    if query.get("error") or not query.get("code") or not returned:
        # установили, а подтверждения входа с нашим state нет: второй раз ставить не нужно, только подтвердить
        done = not query.get("error") and (query.get("code") or query.get("setup_action") == "install")
        return ended("failed", "installed" if done else "oauth_failed")
    if service_hold.is_held(db, link["client_id"]):
        return "service_hold", extra
    if _refuse(db, link) is not None:
        return ("ok" if _now_at(ra.get(db, link["client_id"]), link)[0] == "connected" else "not_offered"), extra
    late = ra.outdated(db, link["client_id"], attempt, host)  # пока человек был на GitHub
    db.rollback()
    if late is not None:
        return ended("failed", late)
    try:
        found, whole, hidden = flow.find_repos(gateway, query, host)
        if len(found) == 1 and not whole and not hidden:
            _connect(db, checker, link, found[0], attempt, host)
            return "ok", {**extra, "study": (link["client_id"], link["created_by"])}
    except ra.ConnectError as e:
        if e.code == "invalid_link":
            db.rollback()
            return e.code, extra
        return ended("failed", e.code)
    extra["choice"] = (nonce_cookie(CHOICE_COOKIE, str(link["id"])),
                       flow._fit_choice(link["client_id"], str(link["id"]), found, whole, attempt,  # noqa: SLF001
                                        host, version=ra.LINK_CONSENT_VERSION, hidden=hidden))
    return ended("choosing", "choose")
