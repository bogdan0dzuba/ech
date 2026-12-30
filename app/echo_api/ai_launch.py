"""Ключи из GitHub в «Ключи ИИ» и включение платных функций командой (решение 1988, `echo-ctl ai-launch`).

Владелец 29.12.2026 поручил перенести ключи и включить замер одному клиенту и переделку без входа в кабинет. Правила те
же, что у кнопок: замер включает `ai_probe_limits.launch`, переделку `rewrite.switch`, картинки `pictures.switch`.

  keys             ключи со стандартного ввода, строки «имя=значение» (NAMES). Ключ того же адреса не трогаем
  probe ХЕШ        вопросы одного клиента и замер: Алиса и Perplexity раз в месяц, не дороже PROBE_MAX_KOP
  rewrite          переделка текста и картинки, пределы на клиента в коде
  stop-probe, stop-rewrite, stop-pictures  выключить то же без кабинета (решение 2059)
  status           состояние, ничего не меняет

Журнал Actions публичный: печатаются только строки «итог: шаг имя=код», без ключей, адресов и названий клиентов. Клиент
это начало sha256 от адреса его сайта."""
import argparse
import hashlib
import logging
import re
import sys

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import access, ai_answer, ai_gateway, ai_keys, ai_panel, company_draft, service_hold
from echo_api import ai_panel_service as panels
from echo_api import ai_probe_limits as lim
from echo_api import ai_probe_live as live
from echo_api import company_profile_service as profiles
from echo_api.models import (
    AiProbeAnswer,
    AiProbeRun,
    AppUser,
    Client,
    CompanyProfileDraft,
    PlatformAuditLog,
    PlatformSecret,
    Site,
    now,
)
from echo_api.publishing import pictures, rewrite

NAMES = ("routerai", "yandex", "yandex_folder")
FOLDER_RE = re.compile(r"[a-z0-9]{20}")
WHO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,45}:[0-9]{1,20}")
SITE_RE = re.compile(r"[0-9a-f]{4}")  # так мало нарочно: по четырем знакам адрес в зоне .ru перебором не узнать
SPECS, PER_MONTH = (live.ALICE, live.PERPLEXITY), 1
PROBE_MAX_KOP = 20_800  # владелец: до 208 рублей в месяц, один клиент
MAX_INPUT = 4096


class Refused(Exception):
    """Код отказа для вывода: только буквы и подчеркивание."""


def say(step: str, **codes) -> None:
    print("итог: %s%s" % (step, "".join(" %s=%s" % kv for kv in codes.items())), flush=True)


def _code(value) -> str:
    """Код из журнала в том виде, который пропускает echo-ctl: латиница, цифры, дефис."""
    return re.sub(r"[^A-Za-z0-9_]+", "-", str(value))[:48] or "none"


def owner(db: Session) -> AppUser:
    """Действие от имени единственного суперадмина: поручение его, в журнале рядом стоит запись о запуске."""
    user = db.scalar(select(AppUser).where(AppUser.platform_role == "super_admin"))
    if user is None:
        raise Refused("no_super_admin")
    return user


def _note(db: Session, step: str, who: str, **detail) -> None:
    db.add(PlatformAuditLog(actor_user_id=None, actor_role="system", action="ai_launch.run", object_id=step,
                            detail={"run": who, **detail}))


# --- ключи --------------------------------------------------------------------------------------------------------

def read_keys(stream) -> dict:
    raw = stream.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        raise Refused("bad_input")
    out = {}
    for line in raw.splitlines():
        name, _, value = line.partition("=")
        if name not in NAMES or name in out:
            raise Refused("bad_input")
        out[name] = value.strip()
    return out


def _has(db: Session, url: str) -> bool:
    return db.scalar(select(PlatformSecret.id).where(PlatformSecret.kind == ai_keys.KIND,
                                                     PlatformSecret.base_url == url).limit(1)) is not None


def add_key(factory, spec: live.Spec, title: str, key: str, model: str, who: str, fetcher=None) -> str:
    """Проверить ключ и сохранить. Любой ключ этого адреса, даже отвергнутый, остается как есть: `kept`."""
    with factory() as db:
        if _has(db, spec.key_url):
            return "kept"
    if not key:
        return "not_given"
    try:
        key = ai_keys.check_key(key)
    except ai_keys.InputError:
        return "bad_key"
    result = ai_keys.fetch_models(spec.key_url, key, fetcher)
    if result.status == "failed":
        return "rejected_%s" % result.error
    if result.models_count is not None and model not in result.models:
        return "no_model"
    with factory() as db:
        ai_keys.lock_kind(db)
        if _has(db, spec.key_url):
            return "kept"
        row = ai_keys.create(db, owner(db), title, spec.key_url, model, key, False)
        _note(db, "keys", who, system=spec.system)
        db.flush()
        ai_keys.store_check(db, row.id, row.key_enc, row.base_url, row.model, result)
        db.commit()
    return "added_" + result.status


def keys(factory, given: dict, who: str, fetcher=None) -> bool:
    router = add_key(factory, live.PERPLEXITY, "RouterAI", given.get("routerai", ""), live.PERPLEXITY.key_model, who,
                     fetcher)
    folder = given.get("yandex_folder", "")
    key = given.get("yandex", "") if folder else ""  # без каталога ключ Алисе не годится
    alice = "bad_folder" if folder and not FOLDER_RE.fullmatch(folder) else add_key(
        factory, live.ALICE, "Алиса, Yandex Search API", key, folder, who, fetcher)
    say("keys", routerai=router, yandex=alice)
    return all(x == "kept" or x.startswith("added_") for x in (router, alice))


# --- замер --------------------------------------------------------------------------------------------------------

def site_hash(url: str) -> str:
    return hashlib.sha256((ai_answer.host_of(url) or "").encode()).hexdigest()[:4]


def client_of(db: Session, wanted: str) -> Client:
    rows = db.execute(select(Client, Site.url).join(Site, Site.client_id == Client.id).where(
        Client.status.is_distinct_from("deleted"), service_hold.not_held(Client.id, service_hold.FULL))).all()
    found = [client for client, url in rows if ai_answer.host_of(url) and site_hash(url) == wanted]
    if len(found) != 1:
        raise Refused("client_not_found" if not found else "client_not_single")
    return found[0]


def site_fields(db: Session, client: Client) -> tuple[dict | None, str]:
    """(поля, код для вывода). Услуги и регионы с сайта клиента: на них строятся вопросы, пока анкету никто не заполнил.
    Анкету не меняет: ее, а с ней и статьи, по-прежнему подтверждает человек (решение 1794). «Предложенные»
    системой услуги это страницы меню, догадка: берем их, только когда ни одной найденной нет, код это называет."""
    row, site = db.get(CompanyProfileDraft, client.id), profiles.site_of(db, client.id)
    if row is None or site is None or row.host != profiles.host_key(site.url):
        return None, "none"

    def sure(item):
        guess = item.get("status") == company_draft.SUGGESTED and item.get("origin") != company_draft.CLIENT
        return company_draft.default_include(item) and not guess

    found = company_draft.render(row.data, row.answers, include=sure, fields=("services", "regions"))
    if found["services"]:
        return found, "approved_from_site"
    return company_draft.render(row.data, row.answers, fields=("services", "regions")), "approved_from_menu"


def approve_panel(db: Session, client: Client, user: AppUser) -> str:
    """Утвержденные вопросы остаются. Иначе готовим по анкете и утверждаем, если проверки пройдены без замечаний."""
    if panels.approved(db, client.id) is not None:
        return "kept"
    if panels.draft(db, client.id) is not None:
        raise Refused("draft_exists")  # его начал человек: утверждать недоделанное нельзя
    spare, done = (None, "approved") if panels.has_services(db, client.id) else site_fields(db, client)
    # в анкете нет короткого названия: берем имя проекта, а если это адрес сайта, то его первое слово
    name = client.name.split(".")[0] if ai_answer.host_of(client.name) else client.name
    named = ai_panel.usable_brand(name) and not ai_panel.brand_doubtful(name)
    panel = panels.start_draft(db, client.id, user.id, spare=spare, brands=(name,) if named else ())
    access.audit(db, user, "ai_panel.draft", object_id=client.id, version=panel.version)
    have = panels.aliases_of(db, panel.id)
    if not have["brands"] and named:
        panels.set_aliases(db, client.id, [name], have["domains"], [
            {"label": c.label, "names": list(c.names), "domains": list(c.domains)} for c in have["competitors"]])
    if problems := panels.problems_of(db, panel):
        raise Refused("panel_" + problems[0]["code"])
    if any(ai_panel.brand_doubtful(b) for b in panels.aliases_of(db, panel.id)["brands"]):
        raise Refused("panel_brand_doubtful")
    panels.approve(db, client.id, user.id)
    access.audit(db, user, "ai_panel.approve", object_id=client.id, version=panel.version)
    return done


def probe(factory, wanted: str, who: str) -> bool:
    if lim.mode() != "live":
        raise Refused("server_off")
    quotes = {s.system: s.quote_kop for s in SPECS}
    with factory() as db:
        lim.lock(db)
        user, client = owner(db), client_of(db, wanted)
        if any(live.key_state(db, s) != "ok" for s in SPECS):
            raise Refused("no_key")
        questions = approve_panel(db, client, user)
        plan = lim.month_plan(quotes, PER_MONTH, 1)
        if lim.clients_with_panel(db) != 1:
            raise Refused("other_clients")
        if plan["total"] > PROBE_MAX_KOP:
            raise Refused("over_budget")
        chosen = lim.chosen(db)  # другой выбор сделал человек: не меняем его, даже если замер остановлен
        if chosen[0] and chosen != (sorted(quotes), PER_MONTH):
            raise Refused("other_choice")
        started = "kept"  # уже идет: лимиты не трогаем
        if not lim.live_flag(db):
            lim.launch(db, user, quotes, PER_MONTH, plan["total"])
            started = "on"
        _note(db, "probe", who, questions=questions, probe=started)
        limit = lim.effective(db).total_month
        db.commit()
    say("probe", questions=questions, probe=started, month_kop=limit)
    return True


# --- переделка и картинки -----------------------------------------------------------------------------------------

def rewriting(factory, who: str, price=ai_gateway.picture_price) -> bool:
    with factory() as db:
        user = owner(db)
        if not ai_gateway.has_key(db):
            raise Refused("no_key")
        text = "kept" if rewrite.switched_on(db) else "on"
        if text == "on":
            rewrite.switch(db, user, True, now())
        _note(db, "rewrite", who, rewrite=text)
        db.commit()
    with factory() as db:
        kop, drawn = pictures.summary(db)["kop"], "kept"
        if kop is None:
            try:
                key = ai_gateway.open_key(db)
                db.commit()
                pictures.switch(db, owner(db), price(key), now())
                _note(db, "pictures", who)
                db.commit()
                kop, drawn = pictures.summary(db)["kop"], "on"
            except ai_gateway.Unavailable:
                db.rollback()
                drawn = "price_unknown"
    say("rewrite", rewrite=text, pictures=drawn, picture_kop=kop or 0, client_kop=rewrite.CLIENT_MONTH_KOP)
    return drawn != "price_unknown"


# --- выключение ---------------------------------------------------------------------------------------------------

STOPS = {  # шаг -> (слово вывода, включено ли, выключить)
    "stop-probe": ("probe", lim.live_flag, lambda db, user: lim.set_live(db, user, False)),
    "stop-rewrite": ("rewrite", rewrite.switched_on, lambda db, user: rewrite.switch(db, user, False, now())),
    "stop-pictures": ("pictures", pictures.switched_on, lambda db, user: pictures.switch(db, user, None, now())),
}


def stop(factory, step: str, who: str) -> bool:
    """То же, что кнопка суперадмина. Начатый запрос доходит до конца, следующий не уйдет. Повтор ничего не меняет."""
    name, is_on, switch_off = STOPS[step]
    with factory() as db:
        lim.lock(db)
        done = "kept_off"
        if is_on(db):
            switch_off(db, owner(db))
            _note(db, step, who)
            done = "off"
        db.commit()
    say("stop", **{name: done})
    return True


# --- состояние ----------------------------------------------------------------------------------------------------

def status(factory) -> bool:
    """Замеры без долей упоминаний: результат клиента виден только в кабинете."""
    with factory() as db:
        now_ = lim.status(db)
        systems, per_month = lim.chosen(db)
        say("status", alice=live.key_state(db, live.ALICE), perplexity=live.key_state(db, live.PERPLEXITY),
            mode=now_["mode"], probe="on" if now_["live"] else "off", systems=len(systems), per_month=per_month,
            clients=now_["clients"], spent_kop=now_["spent"]["live"]["month_kop"],
            limit_kop=now_["effective"]["total_month"])
        text, drawn = rewrite.summary(db, now()), pictures.summary(db)
        say("rewriting", key="ok" if text["has_key"] else "missing", rewrite="on" if text["enabled"] else "off",
            pictures="on" if drawn["enabled"] else "off", asks=text["asks"], month_kop=text["month_kop"])
        for ask in rewrite.tries(db):
            say("asked", channel=_code(ask["channel"]), result=_code(ask["result"]),
                **{name: _code(what) for name, what in zip(("first", "second"), ask["tried"])})
        for run in db.scalars(select(AiProbeRun).where(AiProbeRun.mode == "live")
                              .order_by(AiProbeRun.created_at.desc(), AiProbeRun.system).limit(6)):
            count = dict(db.execute(select(AiProbeAnswer.status, func.count()).where(
                AiProbeAnswer.run_id == run.id).group_by(AiProbeAnswer.status)).all())
            say("run", system=run.system, day=run.planned_for.isoformat(), state=run.status, cost_kop=run.cost_kop,
                full=count.get("ok", 0), partial=count.get("partial", 0),
                empty=sum(count.values()) - count.get("ok", 0) - count.get("partial", 0))
        db.rollback()
    return True


def main(argv=None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(prog="python -m echo_api.ai_launch")
    parser.add_argument("step", choices=("keys", "probe", "rewrite", *STOPS, "status"))
    parser.add_argument("--who", required=True)
    parser.add_argument("--site", default="")
    args = parser.parse_args(argv)
    word = args.step.partition("-")[0]
    from echo_api.database import session_factory

    try:
        if not WHO_RE.fullmatch(args.who) or (args.step == "probe") != bool(SITE_RE.fullmatch(args.site)):
            raise Refused("bad_arguments")
        factory = session_factory()
        if args.step == "keys":
            done = keys(factory, read_keys(sys.stdin), args.who)
        elif args.step == "probe":
            done = probe(factory, args.site, args.who)
        elif args.step == "rewrite":
            done = rewriting(factory, args.who)
        elif args.step in STOPS:
            done = stop(factory, args.step, args.who)
        else:
            done = status(factory)
    except (Refused, panels.PanelError, lim.LimitError) as e:
        say(word, refused=e if isinstance(e, Refused) else e.code)
        return 2
    except Exception as e:  # текст исключения может повторить значение: в журнал только тип
        say(word, failed=type(e).__name__)
        return 1
    return 0 if done else 1


if __name__ == "__main__":
    sys.exit(main())
