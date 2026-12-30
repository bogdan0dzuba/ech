"""Старая статья WordPress уходит с сайта (Issue #1590, этапы 5 и 6): merge, ее адрес ведет на другую статью или
страницу этого же сайта (301), и trash, запись в корзине WordPress. Это поля правки site_edit: предпросмотр, согласие
сотрудника, пределы, журнал и замок сайта общие, здесь только то, чем такая правка отличается.

- Саму запись мы не меняем: и переадресацию, и корзину делает плагин на сайте (retire.php, версия 1.9.0), он же
  возвращает. У объединенной статьи текст остается на месте, у статьи из корзины плагин не дает записать дату,
  по которой WordPress через месяц удалил бы ее насовсем. Насовсем не удаляем никогда.
- Разрешение: отметка плагина с этими словами (wp_credential.can_retire, узнаем при проверке доступа) и нынешний текст
  разрешения в кабинете, если владелец решал там. Нет: к сайту ни одного запроса (off_code).
- Корзине мало согласия: сотрудник отдельно подтверждает, что адрес будет отвечать ошибкой (approve, confirm).
- «Выполнено» значит, что адрес проверен как посетителем: ведет куда надо или статьи по нему нет. Показывает прежнюю
  страницу (кеш, другой плагин) или не отвечает: ждем, а через SETTLE кнопка «Проверить» все возвращает.
- Цепочек нет: статья, на которую уже ведут другие, никуда не уходит, и целью ушедшая не бывает.
"""
import html
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import page_trials
from echo_api import site_edit as se
from echo_api.models import Site, SiteEdit, now
from echo_api.publishing import live_page, page_links, wp_links, wp_text
from echo_api.publishing.page_file import PageFileError
from echo_api.publishing.page_links import page_id
from echo_api.publishing.wordpress import EditError, PostState

GONE = ("applying", "verified", "unknown", "rolling_back")  # статья ушла или могла уйти
HEADINGS = 12  # подзаголовков уходящей статьи в предпросмотре


def off_code(db: Session, client_id, site: Site) -> str | None:
    """Почему убирать старые статьи этого сайта нельзя; None: можно. Сайт не спрашиваем."""
    access = se._access_row(db, client_id, site)
    if access is None:
        return "no_access"
    if not se.old_allowed(db, site.id):
        return "permission_off"
    if not se.accepted_text(db, site.id, (se.OLD_VERSION,)):
        return "retire_permission"
    return None if access.can_retire else "retire_tick"


def allowed(db: Session, site_id) -> bool:
    site = db.get(Site, site_id)
    return site is not None and off_code(db, site.client_id, site) is None


def pairs(db: Session, site_id) -> tuple[set[str], set[str]]:
    """page_id старых статей, которых по их адресу больше нет, и страниц, на которые они ведут."""
    weak, targets = set(), set()
    for url, goal in db.execute(select(SiteEdit.post_url, SiteEdit.retire["url"].as_string()).where(
            SiteEdit.site_id == site_id, SiteEdit.retire.is_not(None), SiteEdit.status.in_(GONE))):
        weak.add(page_id(url))
        if goal:
            targets.add(page_id(goal))
    return weak, targets


def holds(db: Session, client_id, url: str, target: str | None) -> bool:
    """Страница нужна идущей проверке ссылок (docs/PAGE-TRIALS.md): уйдет, и итог проверки исказится."""
    if page_trials.running(db, client_id) is None:
        return False
    from echo_api import page_merge  # page_merge берет отсюда ушедшие статьи: импорт на месте, без цикла

    return page_merge._Trial(db, client_id).holds(url, target)


# ---------- предложение ----------

def propose(db: Session, *, client_id, site: Site, user_id, url, field: str, value, editor) -> SiteEdit:
    code = off_code(db, client_id, site)
    if code:
        raise se.Refused(code)
    address, slug = se._old_page(db, client_id, site, url)
    target, target_slug = None, ""
    if field == se.MERGE:
        target, target_slug = se._link_target(site, value)
        if se._path(target) == se._path(address):
            raise se.Refused("same_page", 422)
        se._not_control(db, client_id, target)
    if holds(db, client_id, address, target):
        raise se.Refused("trial_running")
    se._lock(db, client_id, site.id)
    se._sweep(db, site.id)
    db.commit()

    def read(a):
        st = se._find_old(db, client_id, site, a, address, slug, text=True)
        goal = _goal(db, site, a, target, target_slug) if target else {"to": 0, "url": "", "title": ""}
        _ready(a, st.post_id, field, goal, st.content_sha256)
        return st, goal

    with se._reader(site.id):
        se._proposal_limits(db, site.id)
        try:
            st, goal = se._read(db, client_id, editor, read)
        finally:
            read_id = se._note_read(db, client_id, site.id)
        _shown(editor, st.link)
        if goal["url"]:
            _open_page(editor, goal["url"])
    retire = {**goal, **_facts(db, client_id, site, st)}
    before = "Статья «%s», слов: %d" % (_name(st.title), retire["words"])
    after = ("Адрес ведет на «%s»" % goal["title"] if goal["to"] else
             "Статья в корзине WordPress, ее адрес отвечает ошибкой")
    se._lock(db, client_id, site.id, user_id)
    code = off_code(db, client_id, site)  # выключили, пока читали сайт
    if code:
        db.rollback()
        raise se.Refused(code)
    return se.save_proposal(db, site, st, user_id=user_id, field=field, before=before, after=after, read_id=read_id,
                            seen=retire, retire=retire)


def _name(title: str) -> str:
    return page_links.clean(wp_links.shown(html.unescape(title)))[:500] or "без заголовка"


def _goal(db: Session, site: Site, adapter, target: str, slug: str) -> dict:
    """Запись или страница, на которую поведет адрес: {"to", "url", "title"}."""
    url, title, closed, number = se.find_target(adapter, target, slug)
    if closed:
        raise se.Refused("target_protected")
    if page_id(url) in pairs(db, site.id)[0]:
        raise se.Refused("target_retired")
    return {"to": number, "url": url, "title": _name(title)}


def _ready(adapter, post_id: int, field: str, goal: dict, content: str | None = None) -> None:
    """Плагин возьмется убрать эту статью. Иначе Refused. content: хеш текста, который мы только что прочитали."""
    state = adapter.retire_state(post_id, goal["to"], deadline=adapter.deadline_in(se.CALL_DEADLINE))
    if state is None:
        raise se.Refused("retire_plugin_old")
    if state["to"]:
        raise se.Refused("retired")
    if state["incoming"]:
        raise se.Refused("is_target")
    if state["status"] != "publish":
        raise se.Refused("not_published")
    if field == se.MERGE and (not state["goal"] or page_id(state["goal"]) != page_id(goal["url"])):
        raise se.Refused("target_not_found")
    if field == se.TRASH and not state["trash"]:
        raise se.Refused("no_trash")
    if content is not None and state["content_sha256"] != content:
        raise se.Refused("text_unclear")


def _shown(editor, url: str) -> None:
    """Статья сейчас открывается нам как посетителю: иначе после записи не узнаем, ушла ли она."""
    live = editor.moved(url, None)
    if live not in ("still_there", "soft_redirect"):
        raise se.Refused("page_not_ready" if live == live_page.NOT_READY else "page_not_shown")


def _open_page(editor, url: str) -> None:
    """На сильную страницу можно вести читателя и поиск: она открывается и от поиска не закрыта."""
    head = editor.head(url)
    if head.state != live_page.OK:
        raise se.Refused("target_not_ready" if head.state == live_page.NOT_READY else "target_closed")
    if head.robots & {"noindex", "none"}:
        raise se.Refused("target_noindex")


def _facts(db: Session, client_id, site: Site, st: PostState) -> dict:
    """Что теряем: сотрудник видит это до согласия. visits и linked: None, если данных нет."""
    from echo_api import page_merge, page_watch  # они читают site_edit: импорт на месте, без цикла

    try:
        headings = [b["text"] for b in wp_text.outline(st.content) if b["kind"] == "h" and b["text"]]
        words = wp_text.words(st.content)
    except PageFileError:
        headings, words = [], len(wp_links.page_words(st.rendered).split())
    me = page_id(st.link)
    linked = page_merge._linked(db, client_id, site.id)
    return {"words": words, "headings": [h[:200] for h in headings[:HEADINGS]],
            "visits": page_watch._of(page_watch._visits(db, client_id, site), st.link),
            "linked": None if linked is None else len(linked.get(me, set()) - {me})}


# ---------- запись, сверка, возврат ----------

def _deal(edit: SiteEdit) -> dict:
    """О чем договорились: база хранит retire у каждой такой правки (ck_site_edit_retire)."""
    return edit.retire or {}


def _left(edit: SiteEdit, state: dict) -> bool:
    """Статья ушла так, как договорились."""
    if edit.field == se.MERGE:
        return state["status"] == "publish" and state["to"] == _deal(edit)["to"]
    return state["status"] == "trash"


def _here(state: dict) -> bool:
    return state["status"] == "publish" and not state["to"]


def _put(adapter, edit: SiteEdit, back: bool = False) -> dict:
    return adapter.put_retire(edit.post_id, "move" if edit.field == se.MERGE else "trash", to=_deal(edit)["to"],
                              undo=back, content=None if back else (edit.snapshot or {}).get("content_sha256"),
                              deadline=adapter.deadline_in(se.CALL_DEADLINE))


def _state(adapter, edit: SiteEdit) -> dict | None:
    return adapter.retire_state(edit.post_id, _deal(edit)["to"], deadline=adapter.deadline_in(se.CALL_DEADLINE))


def apply(db: Session, edit: SiteEdit, adapter, editor) -> None:
    def stop(status, code, outcome="refused", action="read_before"):
        return se._finish(db, edit.id, "applying", status, code, outcome, action)

    try:
        _shown(editor, edit.post_url)
        if _deal(edit)["url"]:  # согласие ждет до трех суток: сильную страницу за это время могли закрыть
            _open_page(editor, _deal(edit)["url"])
        _ready(adapter, edit.post_id, edit.field, _deal(edit))
        st = adapter.read_post(edit.post_id, deadline=adapter.deadline_in(se.CALL_DEADLINE))
    except EditError as e:
        return stop("failed", "read_" + e.code, "error")
    except se.Refused as e:
        return stop("failed", e.code)
    code = se._drift(db, edit, st)
    if code:
        return stop("failed", code)
    if st.modified != edit.before_modified or edit.before_state != se._state_sha(st):
        return stop("stale", "changed_on_site")
    code = se.may_write(db, edit)
    if code:
        return stop("failed", code)
    if holds(db, edit.client_id, edit.post_url, _deal(edit)["url"] or None):  # проверку начали после согласия
        return stop("failed", "trial_running")
    if not se.note_write(db, edit, se._snapshot(st)):
        return db.rollback()
    lost, done = None, False
    try:
        done = _left(edit, _put(adapter, edit))
    except EditError as e:
        if e.code == "conflict":
            return stop("stale", "changed_on_site", action="write")
        if not e.sent:
            return stop("failed", "write_" + e.code, "error", "write")
        lost = e.code
    _settle(db, edit, adapter, editor, "applying", lost, done)


def _settle(db: Session, edit: SiteEdit, adapter, editor, expect: str, lost: str | None = None,
            done: bool = False) -> None:
    """Что стало с сайтом после записи. expect: applying сразу после нее, rolling_back по кнопке «Проверить».
    done: плагин ответил, что статья ушла; чтение, которое этого не видит, пришло из кеша."""
    action = "verify" if expect == "applying" else "check"

    def end(status, code, outcome="error", **values):
        return se._finish(db, edit.id, expect, status, code, outcome, action, **values)

    try:
        state = _state(adapter, edit)
        if state is None:
            return end("unknown", "retire_gone")
        early = se._just_sent(db, edit.id, "write")
        if not _left(edit, state):
            if not _here(state):
                return end("unknown", "diverged", "refused")
            if done:
                return end("unknown", "read_stale")
            if early and (lost or expect != "applying"):  # запрос мог дойти и лечь на сайт позже нашего чтения
                unsure = "reply_unconfirmed" if lost == "no_reply" else "reply_error"
                return end("unknown", unsure if lost else "too_early")
            return end("failed", "not_applied")
        if edit.field == se.MERGE:
            st = adapter.read_post(edit.post_id, deadline=adapter.deadline_in(se.CALL_DEADLINE))
            if not _same_post(edit.snapshot, st) and expect == "applying":
                return _undo(db, edit, adapter, expect, "mismatch")
    except EditError as e:
        return end("unknown", action + "_" + e.code)
    live = editor.moved(edit.post_url, _deal(edit)["url"] or None)
    # корзина: WordPress и плагины SEO сами ведут пропавший адрес на похожую страницу, статьи по нему все равно нет
    if live == live_page.OK or edit.field == se.TRASH and live in ("wrong_target", "not_permanent"):
        return end("verified", lost and "reply_lost", "ok", verified_at=now())
    if early:
        return end("unknown", "live_wait")
    if se._restored(db):
        return end("unknown", "restore_hold", "refused")
    _undo(db, edit, adapter, expect, "not_checked" if live == live_page.NOT_READY else "not_seen")


def _same_post(snap: dict | None, st: PostState) -> bool:
    """Сама статья осталась до байта прежней."""
    return snap is not None and {**snap, "modified": ""} == {**se._snapshot(st), "modified": ""}


def _undo(db: Session, edit: SiteEdit, adapter, expect: str, code: str) -> None:
    se._step(db, edit, expect, "verify", "error", reason=code)
    se._event(db, edit.client_id, edit.site_id, edit.id, "auto_rollback", "sent", field=edit.field)
    db.commit()
    state = None
    try:
        _put(adapter, edit, back=True)
    except EditError:
        pass  # исход проверит чтение ниже
    try:
        state = _state(adapter, edit)
    except EditError:
        pass
    if state is not None and _here(state):
        return se._finish(db, edit.id, expect, "failed", code, "ok", "auto_rollback", rolled_back_at=now())
    se._finish(db, edit.id, expect, "unknown", "rollback_unverified", "error", "auto_rollback")


def rollback(db: Session, edit: SiteEdit, adapter, editor, may_return: Callable[[], str | None]) -> None:
    """may_return: замок сайта и последняя проверка перед записью (site_edit)."""
    def stay(code):
        return se._back(db, edit.id, "verified", code, "rollback")

    try:
        state = _state(adapter, edit)
    except EditError as e:
        return stay("read_" + e.code)
    if state is None:
        return stay("retire_gone")
    if _here(state):
        return se._finish(db, edit.id, "rolling_back", "rolled_back", "already", "ok", "rollback", rolled_back_at=now())
    if not _left(edit, state):  # адрес теперь ведет в другое место: это сделали не мы
        return stay("changed_since")
    if not state["free"]:
        return stay("address_taken")
    code = may_return()
    if code:
        return stay(code)
    se._event(db, edit.client_id, edit.site_id, edit.id, "rollback_write", "sent", field=edit.field)
    db.commit()
    try:
        _put(adapter, edit, back=True)
    except EditError as e:
        if e.code == "conflict":
            return stay("changed_since")
        if not e.sent:
            return stay("rollback_" + e.code)
    _returned(db, edit, adapter, editor, "rollback")


def _returned(db: Session, edit: SiteEdit, adapter, editor, action: str) -> None:
    """Статья снова на своем адресе? Сайт может еще отдавать прежний ответ из кеша: говорим об этом, но она уже там."""
    try:
        state = _state(adapter, edit)
        if state is None or not _here(state):
            return se._finish(db, edit.id, "rolling_back", "unknown", "rollback_unverified", "error", action)
        st = adapter.read_post(edit.post_id, deadline=adapter.deadline_in(se.CALL_DEADLINE))
    except EditError as e:
        return se._finish(db, edit.id, "rolling_back", "unknown", "verify_" + e.code, "error", action)
    moved = st.link != edit.post_url
    late = not moved and editor.moved(edit.post_url, None) not in ("still_there", "soft_redirect")
    code = "new_address" if moved else "live_late" if late else None
    se._finish(db, edit.id, "rolling_back", "rolled_back", code, "ok", action, rolled_back_at=now())


def check(db: Session, edit: SiteEdit, adapter, editor, phase) -> None:
    """Исход неизвестен. До возврата решает _settle, после него: вернулась ли статья."""
    if phase != "rollback":
        return _settle(db, edit, adapter, editor, "rolling_back")
    try:
        state = _state(adapter, edit)
    except EditError as e:
        return se._finish(db, edit.id, "rolling_back", "unknown", "check_" + e.code, "error", "check")
    if state is not None and _left(edit, state):
        early = se._just_sent(db, edit.id, "rollback_write")
        return se._finish(db, edit.id, "rolling_back", "unknown" if early else "verified",
                          "rollback_early" if early else None, "ok", "check")
    _returned(db, edit, adapter, editor, "check")


def view(edit: SiteEdit, staff: bool) -> dict | None:
    """Что показать на карточке. Визиты Метрики видит только сотрудник, который решает."""
    if edit.retire is None:
        return None
    return {k: edit.retire.get(k) for k in ("url", "title", "words", "headings", "linked")} | {
        "visits": edit.retire.get("visits") if staff else None}
