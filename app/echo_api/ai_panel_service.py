"""Панель контрольных вопросов в базе: черновик по шаблонам брифа, правка и утверждение админом, предложения клиента
(Issue #658, docs/AI-VISIBILITY.md, 3.1 и 3.6). Сети и моделей нет.

Жизнь панели: черновик (версия N+1; из утвержденной копируются вопросы с теми же `question_key` и варианты названий,
без утвержденной вопросы строятся шаблонами из брифа) -> правка админом -> утверждение (прежняя утвержденная становится
«заменена»). Утвержденную версию не правят: замеры ссылаются на нее, и сравнение идет только внутри версии. Клиент видит
утвержденную панель и может предложить замену формулировки; предложение ничего не меняет, пока админ не внесет его в
новую версию. Ни модель, ни служба замеров панель сами не меняют.
"""
from dataclasses import replace
from datetime import timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from echo_api import ai_answer as aa
from echo_api import ai_panel as ap
from echo_api import domain_names as dn
from echo_api import strategy_service
from echo_api.ai_panel import PanelError
from echo_api.db_locks import person_first
from echo_api.models import AiBrandAlias, AiPanel, AiPanelQuestion, AuditLog, Brief, Client, Site, now

BRAND, DOMAIN, COMP_NAME, COMP_DOMAIN = "brand", "domain", "competitor_name", "competitor_domain"
MAX_DRAFT_QUESTIONS = 30  # в черновике можно держать лишние для сравнения: утверждение требует не больше 20
MAX_ALIASES = 30
SUGGESTION_MAX_PER_DAY = 20
__all__ = ["PanelError"]
KEEP = object()  # «не менять» для необязательных полей правки (None означает «очистить»)


def _lock(db: Session, client_id) -> None:
    """Блокировка клиента: две правки одной панели идут по очереди, версии не пересекаются."""
    db.execute(select(Client.id).where(Client.id == client_id).with_for_update())


def _site(db: Session, client_id) -> Site:
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if site is None:
        raise PanelError("no_site", 409)
    return site


def _panel(db: Session, client_id, status: str) -> AiPanel | None:
    return db.scalar(select(AiPanel).where(AiPanel.client_id == client_id, AiPanel.status == status))


def approved(db: Session, client_id) -> AiPanel | None:
    return _panel(db, client_id, "approved")


def draft(db: Session, client_id) -> AiPanel | None:
    return _panel(db, client_id, "draft")


def _draft_required(db: Session, client_id) -> AiPanel:
    panel = draft(db, client_id)
    if panel is None:
        raise PanelError("no_draft", 404)
    return panel


def questions_of(db: Session, panel_id) -> list[AiPanelQuestion]:
    return list(db.scalars(select(AiPanelQuestion).where(AiPanelQuestion.panel_id == panel_id)
                           .order_by(AiPanelQuestion.position, AiPanelQuestion.question_key)))


def aliases_of(db: Session, panel_id) -> dict:
    """Варианты панели в виде для разбора ответа: {brands, domains, competitors: [Competitor]}."""
    rows = db.scalars(select(AiBrandAlias).where(AiBrandAlias.panel_id == panel_id)
                      .order_by(AiBrandAlias.kind, AiBrandAlias.label, AiBrandAlias.value)).all()
    comps: dict = {}
    for r in rows:
        if r.kind in (COMP_NAME, COMP_DOMAIN):
            names, domains = comps.setdefault(r.label, ([], []))
            (names if r.kind == COMP_NAME else domains).append(r.value)
    return {"brands": [r.value for r in rows if r.kind == BRAND],
            "domains": [r.value for r in rows if r.kind == DOMAIN],
            "competitors": [aa.Competitor(label, tuple(n), tuple(d)) for label, (n, d) in sorted(comps.items())]}


def analysis_config(db: Session, panel_id) -> dict:
    """Аргументы `ai_answer.analyze` для замеров этой панели."""
    a = aliases_of(db, panel_id)
    return {"domains": a["domains"], "brands": a["brands"], "competitors": a["competitors"]}


# --- черновик -----------------------------------------------------------------------------------------------------

def _brief_inputs(db: Session, client_id, site: Site) -> tuple[ap.PanelInputs, list]:
    domain = aa.host_of(site.url)
    if domain is None:
        raise PanelError("bad_site", 409)
    row = db.get(Brief, client_id)
    data = row.data if row else {}
    services = ap.parse_list(data.get("services"), 20) or ap.parse_list(data.get("topic"), 20)
    # company бывает описанием в несколько абзацев (предел 5000), а не названием: названием бренда считаем только одну
    # короткую строку, иначе вопросы «о бренде» и запрещенные формы строились бы из куска описания (и alias_core падал).
    company = (data.get("company") or "").strip()
    if "\n" in company or len(company) > aa.MAX_ALIAS:
        company = ""
    inputs = ap.PanelInputs(domain=domain, company=company,
                            services=services, regions=ap.parse_list(data.get("regions"), 10))
    return inputs, ap.parse_competitors(data.get("competitors"))


def has_services(db: Session, client_id) -> bool:
    return bool(_brief_inputs(db, client_id, _site(db, client_id))[0].services)


def _add_aliases(db: Session, panel: AiPanel, brands, domains, competitors) -> None:
    for b in brands:
        db.add(AiBrandAlias(panel_id=panel.id, client_id=panel.client_id, kind=BRAND, value=b))
    for d in domains:
        db.add(AiBrandAlias(panel_id=panel.id, client_id=panel.client_id, kind=DOMAIN, value=d))
    for c in competitors:
        for n in c.names:
            db.add(AiBrandAlias(panel_id=panel.id, client_id=panel.client_id, kind=COMP_NAME, value=n, label=c.label))
        for d in c.domains:
            db.add(AiBrandAlias(panel_id=panel.id, client_id=panel.client_id, kind=COMP_DOMAIN, value=d, label=c.label))


def start_draft(db: Session, client_id, user_id, spare: dict | None = None, brands=()) -> AiPanel:
    """Новый черновик: копия утвержденной панели (те же ключи вопросов) или шаблоны из брифа. Один на клиента. spare:
    тексты полей services и regions, если услуг в анкете нет (черновик «О компании», решение 1992). brands: название,
    если его нет в анкете: услуги с ним в вопросы не идут."""
    _lock(db, client_id)
    if draft(db, client_id) is not None:
        raise PanelError("draft_exists", 409)
    site = _site(db, client_id)
    version = (db.scalar(select(func.max(AiPanel.version)).where(AiPanel.client_id == client_id)) or 0) + 1
    prev = approved(db, client_id)
    panel = AiPanel(client_id=client_id, site_id=site.id, version=version, status="draft", created_by=user_id,
                    brief_sha=strategy_service.cloud_brief_sha(db, client_id),
                    locale=prev.locale if prev else "ru", region=prev.region if prev else None,
                    transfer_ack=prev.transfer_ack if prev else False)
    inputs, competitors = _brief_inputs(db, client_id, site)
    if spare and not inputs.services:
        inputs = replace(inputs, services=ap.parse_list(spare.get("services"), 20),
                         regions=inputs.regions or ap.parse_list(spare.get("regions"), 10))
    if prev is None:
        drafts, _notes = ap.generate(inputs, () if ap.usable_brand(inputs.company) else brands)
        panel.region = inputs.regions[0][:100] if inputs.regions else None
    db.add(panel)
    db.flush()
    if prev is not None:
        for q in questions_of(db, prev.id):
            db.add(AiPanelQuestion(panel_id=panel.id, client_id=client_id, question_key=q.question_key, kind=q.kind,
                                   text=q.text, topic=q.topic, position=q.position))
        old = aliases_of(db, prev.id)
        _add_aliases(db, panel, old["brands"], old["domains"], old["competitors"])
    else:
        for i, q in enumerate(drafts, 1):
            db.add(AiPanelQuestion(panel_id=panel.id, client_id=client_id, question_key=q.key, kind=q.kind, text=q.text,
                                   topic=q.topic, position=i))
        # название слишком короткое для поиска или одна организационная форма: админ задает варианты сам
        brands = [inputs.company] if ap.usable_brand(inputs.company) else []
        _add_aliases(db, panel, brands, [inputs.domain], competitors)
    db.flush()
    return panel


def discard_draft(db: Session, client_id) -> None:
    _lock(db, client_id)
    panel = _draft_required(db, client_id)
    db.delete(panel)  # вопросы и варианты уходят каскадом; замеров у черновика нет (замер только по утвержденной)
    db.flush()


def _question(db: Session, panel_id, key) -> AiPanelQuestion:
    row = db.get(AiPanelQuestion, (panel_id, key)) if isinstance(key, str) else None
    if row is None:
        raise PanelError("question_not_found", 404)
    return row


def _checked_text(text) -> str:
    bad = ap.text_problem(text)
    if bad:
        raise PanelError(bad, 422)
    return text


def edit_question(db: Session, client_id, key, text=None, kind=None, topic=KEEP) -> AiPanelQuestion:
    """Правка вопроса черновика. topic=QuestionDraft (по умолчанию): не менять; None или строка: задать."""
    _lock(db, client_id)
    panel = _draft_required(db, client_id)
    row = _question(db, panel.id, key)
    if text is not None:
        row.text = _checked_text(text)
    if kind is not None:
        if kind not in (ap.GENERAL, ap.BRANDED):
            raise PanelError("bad_kind", 422)
        row.kind = kind
    if topic is not KEEP:
        if topic is not None and (not isinstance(topic, str) or len(topic) > ap.MAX_TOPIC):
            raise PanelError("bad_topic", 422)
        row.topic = topic
    db.flush()
    return row


def add_question(db: Session, client_id, text, kind, topic=None) -> AiPanelQuestion:
    _lock(db, client_id)
    panel = _draft_required(db, client_id)
    rows = questions_of(db, panel.id)
    if len(rows) >= MAX_DRAFT_QUESTIONS:
        raise PanelError("too_many_questions", 422)
    if kind not in (ap.GENERAL, ap.BRANDED):
        raise PanelError("bad_kind", 422)
    if topic is not None and (not isinstance(topic, str) or len(topic) > ap.MAX_TOPIC):
        raise PanelError("bad_topic", 422)
    used = {r.question_key for r in rows}
    key = next("x%02d" % n for n in range(1, 100) if "x%02d" % n not in used)
    row = AiPanelQuestion(panel_id=panel.id, client_id=client_id, question_key=key, kind=kind, text=_checked_text(text),
                          topic=topic, position=min(99, max([r.position for r in rows] + [0]) + 1))
    db.add(row)
    db.flush()
    return row


def remove_question(db: Session, client_id, key) -> None:
    _lock(db, client_id)
    panel = _draft_required(db, client_id)
    db.delete(_question(db, panel.id, key))
    db.flush()


def set_aliases(db: Session, client_id, brands, domains, competitors, transfer_ack=None) -> AiPanel:
    """Варианты названия, домены клиента и конкуренты черновика целиком (заменяют прежние). brands: строки (проверка
    `ai_answer.alias_core`), domains: домены (в ASCII по IDNA 2008), competitors: [{label, names, domains}] до 10."""
    _lock(db, client_id)
    panel = _draft_required(db, client_id)
    if not all(isinstance(x, list) for x in (brands, domains, competitors)):
        raise PanelError("bad_aliases", 422)
    if len(brands) + len(domains) > MAX_ALIASES or len(competitors) > ap.MAX_COMPETITORS:
        raise PanelError("too_many_aliases", 422)
    clean_brands, clean_domains, comps = [], [], []
    for b in brands:
        try:
            aa.alias_core(b)
        except ValueError as exc:
            raise PanelError(str(exc), 422, field="brands") from None
        if b.strip() not in clean_brands:
            clean_brands.append(b.strip())
    for d in domains:
        try:
            ascii_d = dn.ascii_domain(d)
        except ValueError:
            raise PanelError("bad_domain", 422, field="domains") from None
        if ascii_d not in clean_domains:
            clean_domains.append(ascii_d)
    for c in competitors:
        if not isinstance(c, dict) or not isinstance(c.get("label"), str) or not 1 <= len(c["label"].strip()) <= 100:
            raise PanelError("bad_competitor", 422)
        names, doms = c.get("names") or [], c.get("domains") or []
        if not isinstance(names, list) or not isinstance(doms, list) or not (names or doms):
            raise PanelError("bad_competitor", 422)
        if len(names) + len(doms) > 10:
            raise PanelError("bad_competitor", 422)
        try:
            for n in names:
                aa.alias_core(n)
            doms = [dn.ascii_domain(d) for d in doms]
        except ValueError as exc:
            raise PanelError("bad_competitor", 422, reason=str(exc)) from None
        comps.append(aa.Competitor(c["label"].strip(), tuple(n.strip() for n in names), tuple(doms)))
    if len({c.label for c in comps}) != len(comps):
        raise PanelError("bad_competitor", 422)
    db.execute(delete(AiBrandAlias).where(AiBrandAlias.panel_id == panel.id))
    db.flush()
    _add_aliases(db, panel, clean_brands, clean_domains, comps)
    if transfer_ack is not None:
        panel.transfer_ack = bool(transfer_ack)
    db.flush()
    return panel


def problems_of(db: Session, panel: AiPanel) -> list[dict]:
    """Что мешает утвердить панель (пустой список: можно)."""
    a = aliases_of(db, panel.id)
    out = []
    if not a["brands"]:
        out.append({"code": "no_brand"})
    if not a["domains"]:
        out.append({"code": "no_domain"})
    drafts = [ap.QuestionDraft(q.question_key, q.kind, q.text, q.topic) for q in questions_of(db, panel.id)]
    if a["domains"]:
        out += ap.validate(drafts, a["brands"], a["domains"], panel.transfer_ack)
    return out


def approve(db: Session, client_id, user_id) -> AiPanel:
    """Утвердить черновик: проверки панели пройдены, прежняя утвержденная становится «заменена»."""
    _lock(db, client_id)
    panel = _draft_required(db, client_id)
    found = problems_of(db, panel)
    if found:
        raise PanelError("panel_invalid", 422, problems=found)
    current = now()
    prev = approved(db, client_id)
    if prev is not None:
        prev.status, prev.superseded_at = "superseded", current
        db.flush()  # частичный уникальный индекс: утвержденная одна
    panel.status, panel.approved_at, panel.approved_by = "approved", current, user_id
    db.flush()
    return panel


# --- предложения клиента -------------------------------------------------------------------------------------------

def suggest(db: Session, client_id, user_id, key, text) -> AiPanelQuestion:
    """Предложение клиента заменить формулировку вопроса утвержденной панели. Хранится рядом, ничего не меняет. Проверки
    те же, что у вопроса: длина, персональные данные, для `general` нет названия и домена клиента."""
    person_first(db, user_id)
    _lock(db, client_id)
    panel = approved(db, client_id)
    if panel is None:
        raise PanelError("no_panel", 404)
    row = _question(db, panel.id, key)
    _checked_text(text)
    if ap.pii_problem(text):
        raise PanelError("pii", 422)
    a = aliases_of(db, panel.id)
    if row.kind == ap.GENERAL and a["domains"] and ap.leaks(text, ap.forbidden_forms(a["brands"], a["domains"])):
        raise PanelError("brand_in_general", 422)
    today = db.scalar(select(func.count()).select_from(AuditLog).where(
        AuditLog.client_id == client_id, AuditLog.action == "ai_panel.suggest",
        AuditLog.created_at > now() - timedelta(days=1)))
    if today >= SUGGESTION_MAX_PER_DAY:
        raise PanelError("rate_limited", 429)
    row.suggested_text, row.suggested_at, row.suggested_by = text, now(), user_id
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action="ai_panel.suggest",
                    object_id=str(panel.id), detail={"key": key}))
    db.flush()
    return row


# --- представления ------------------------------------------------------------------------------------------------

def _iso(value):
    return value.isoformat() if value else None


def _panel_view(db: Session, panel: AiPanel, admin: bool) -> dict:
    out = {"version": panel.version, "status": panel.status, "locale": panel.locale, "region": panel.region,
           "approved_at": _iso(panel.approved_at),
           "questions": [{"key": q.question_key, "kind": q.kind, "text": q.text, "topic": q.topic,
                          "suggestion": q.suggested_text, "suggested_at": _iso(q.suggested_at)}
                         for q in questions_of(db, panel.id)]}
    if admin:
        a = aliases_of(db, panel.id)
        out.update({"created_at": _iso(panel.created_at), "brief_sha": panel.brief_sha,
                    "transfer_ack": panel.transfer_ack, "brands": a["brands"], "domains": a["domains"],
                    "competitors": [{"label": c.label, "names": list(c.names), "domains": list(c.domains)}
                                    for c in a["competitors"]]})
        if panel.status == "draft":
            out["problems"] = problems_of(db, panel)
        # возможные повторы вопросов и сомнительное название: замечания для админа, утверждению не мешают (решение 984)
        doubtful = [{"code": "brand_doubtful", "value": b} for b in a["brands"] if ap.brand_doubtful(b)]
        out["warnings"] = doubtful + ap.near_duplicates(
            [ap.QuestionDraft(q.question_key, q.kind, q.text, q.topic) for q in questions_of(db, panel.id)])
    return out


def admin_view(db: Session, client_id) -> dict:
    """Для админки: утвержденная, черновик, число прежних версий."""
    cur, dr = approved(db, client_id), draft(db, client_id)
    return {"approved": _panel_view(db, cur, True) if cur else None, "draft": _panel_view(db, dr, True) if dr else None,
            "versions": db.scalar(select(func.count()).select_from(AiPanel).where(AiPanel.client_id == client_id))}


def client_view(db: Session, client_id) -> dict:
    """Для кабинета: только утвержденная панель (вопросы, язык, регион, свое предложение замены). Нет утвержденной:
    `panel` пусто и кабинет показывает честное пустое состояние. Варианты названия и конкуренты клиенту не отдаются."""
    cur = approved(db, client_id)
    return {"panel": _panel_view(db, cur, False) if cur else None}
