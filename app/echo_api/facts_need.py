"""Хватит ли сведений о компании на оплаченные статьи и о чем спросить клиента (Issue #2080, docs/ADMIN.md, 4б-3).

Новая тема проходит, только если называет факт из брифа (topic_value, решение 1836), поэтому набор тем не бывает
больше `topic_value.capacity`. Считаем заранее по тому же тексту, что уходит автору, и сравниваем с тем, сколько
статей набор должен дать. По одному брифу набор обновляется не чаще раза в 28 дней (docs/CONTENT-QUEUE-RUN.md),
значит, ему хватает статей на месяц, а под конец оплаченного срока остатка. Темы согласованного плана и свободные темы
действующего набора уже есть.

Вопросы собираются по услугам клиента из готовых фраз, без нейросети. Сайты и сеть не опрашиваются.
"""
import math
import re
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import brief, labels, service_package, strategy_next
from echo_api import topic_value as tv
from echo_api.company_draft import PRIORITY_PREFIX
from echo_api.models import (
    Brief,
    CompanyProfileChange,
    CompanyProfileDraft,
    CompanyProfileRun,
    StrategyTopicSet,
)
from echo_api.strategy import stemset
from echo_api.yandex_api import host_of

RULES = 10  # версия правил сайта, с которой читаются примеры работ и вопросы (решение 1845)
QUESTIONS_MAX, QUESTIONS_MIN = 5, 3  # одного вопроса мало: на него может не быть ответа
SERVICE_MAX = 80  # длиннее это абзац, а не название услуги
# почему клиента пока не спрашиваем: находки с сайта ждут сотрудника, сайт еще не прочитан
FINDS, SITE = "finds", "site"


@dataclass(frozen=True)
class Facts:
    text: str  # облачный бриф: его же получает автор
    services: str  # услуги в том виде, в каком они уходят наружу
    own: bool  # опыт или факты в анкете есть
    wait: str | None

    @cached_property
    def have(self) -> int:
        return len(tv.usable(self.text))

    @cached_property
    def enough(self) -> int:
        return tv.capacity(self.text)


def confirmed(db: Session, sites: dict) -> dict:
    """{клиент: Facts} у подтвердивших «О компании»: до этого анкета не заполнена, и считать по ней рано."""
    ids = list(sites)
    rows = db.execute(select(Brief.client_id, Brief.data, CompanyProfileDraft.host).join(
        CompanyProfileDraft, CompanyProfileDraft.client_id == Brief.client_id).where(
        Brief.client_id.in_(ids), CompanyProfileDraft.confirmed_at.is_not(None))).all()
    read = set(db.scalars(select(CompanyProfileRun.client_id).join(
        CompanyProfileDraft, (CompanyProfileDraft.client_id == CompanyProfileRun.client_id)
        & (CompanyProfileDraft.host == CompanyProfileRun.host)).where(
        CompanyProfileRun.client_id.in_(ids), CompanyProfileRun.status.in_(("done", "partial")),
        CompanyProfileRun.extractor_version >= RULES)))
    finds = set(db.scalars(select(CompanyProfileChange.client_id).where(
        CompanyProfileChange.client_id.in_(ids), CompanyProfileChange.field.in_(brief.OWN_FACTS),
        CompanyProfileChange.status == "pending")))
    out = {}
    for cid, data, host in rows:
        own = brief.has_own_facts(data)
        # анкету без опыта и фактов новые правила перечитывают с сайта сами (company_profile_service._rules_grew), ждем
        # их
        wait = SITE if host != host_of(sites[cid].url) or not (own or cid in read) else FINDS if cid in finds else None
        services = brief.hidden_fields(data)["services"]
        out[cid] = Facts(brief.public_text(data), services if isinstance(services, str) else "", own, wait)
    return out


def last_sets(db: Session, ids: list) -> dict[object, datetime]:
    """{клиент: когда загружен последний набор тем}."""
    T = StrategyTopicSet
    rows = db.execute(select(T.client_id, func.max(T.imported_at)).where(T.client_id.in_(ids)).group_by(T.client_id))
    return {cid: at for cid, at in rows}


def short(db: Session, client_id, facts: Facts) -> int | None:
    """Сколько статей нужно от следующего набора, если фактов на них не хватит. None: хватает, набор пока не нужен
    или тарифа нет."""
    # больше месяца набору не нужно: дальше не считаем
    if (service_package.month_cap(db, client_id)[0] or 0) <= facts.enough:
        return None
    need = strategy_next.uncovered(db, client_id)
    return need if need > facts.enough else None


def has_tariff(db: Session, client_id) -> bool:
    return bool(service_package.open_package(db, client_id) and service_package.month_cap(db, client_id)[0])


# ---------- вопросы ----------

_BULLET = re.compile(r"^\s*(?:[-*•·#>|_]+|\d{1,2}[.)])\s*")
_NAME_END = re.compile(r"[;:|!?*_]|,\s|\s[—–-]\s|\.(?:\s|$)|\(")
_PRICE_TAIL = re.compile(r"\s*(?:\b(?:от|до|за|по|цена|стоимость)\s+)*\b\d[\d\s.,]*(?:(?:тыс|млн)\w*\.?\s*)?"
                         r"(?:р\b|руб|₽).*|\s*\b(?:от|до|за|по)\s+\d.*", re.IGNORECASE)
# строка говорит об услугах, но сама не услуга: заголовок, отказ, условие, рассказ о себе
_NOT_NAME = re.compile(r"\s*(?:(?:(?:наши|основные|все|другие|дополнительные)\s+)?услуги(?:\s+компании)?\s*[:.]?\s*$"
                       r"|(?:не|нет|без|кроме|мы|наш\w*|вы|ваш\w*|срок\w*|цен[аы]\w*|стоимость|оплата"
                       r"|скидк\w*|гаранти[яиюй]|прочее"
                       r"|также|есть|работа(?:ем|ю)|дела(?:ем|ю)|занима(?:емся|юсь)|оказыва(?:ем|ю)|предлага(?:ем|ю)"
                       r"|выполня(?:ем|ю)|произвожу|производим|прода(?:ем|ю)|помога(?:ем|ю)|изготавлива(?:ем|ю))\b"
                       r"|.*(?:https?:|www\.|@|\bне\s+\w+(?:ем|им|ю)(?:ся)?\b))", re.IGNORECASE)
_MONEY = re.compile(r"\d(?:[\d.,]*)(?: (?:тыс|млн)\w*)? (?:р|руб\w*)\b")
_TERM = re.compile(r"\b(?:дн(?:я|ей|и|ю|ем)|день|сут(?:ок|ки)|час(?:а|ов|ы)?|недел\w+|месяц\w*)\b")
# «что сделали» узнается по окончанию, и под него подходят обычные слова: здесь из-за них пропал бы вопрос о случае
_NOUN = re.compile(r"(?:материал|персонал|метал|отдел|раздел|предел|филиал|канал|портал|журнал|терминал|капитал"
                   r"|потенциал|сигнал)\w*"
                   r"|(?:стек|мас|теп|чис|крес|зерка|одея|нача|прави)ло|шко?а?ла|сила|(?:мебе|моде|дета|неде|пане|це|зем|отрас|кров"
                   r"|торгов|ста|эма|кабе|до)ли|(?!хо)\w+(?:и|а|я)тели")


def _told_case(fact: str) -> bool:
    return any(not _NOUN.fullmatch(m.group()) for m in tv.DONE.finditer(fact))


# вид сведения: о чем спросить и как, если такое сведение уже есть, а нужно еще
KINDS = {
    "price": ("от какой суммы начинается цена и от чего она зависит?",
              "что входит в цену, а за что доплачивают отдельно?"),
    "term": ("сколько времени проходит от заявки до готового результата?",
             "что чаще всего задерживает работу и на сколько?"),
    "case": ("расскажите один случай из работы. С чем к вам пришли и что вы сделали?",
             "расскажите еще один случай из работы. С чем к вам пришли и что вы сделали?"),
    "guarantee": ("какую гарантию вы даете и что она покрывает?",
                  "что вы делаете, если клиенту не понравился результат?"),
    "faq": ("о чем чаще всего спрашивают до покупки и что вы отвечаете?",
            "о чем еще часто спрашивают и что вы отвечаете?"),
}


def _is_name(name: str) -> bool:
    """Название начинается словом в именительном падеже, и в нем нет отказа. Кусок фразы, порванной по запятой
    («Подбор мебели по размеру, цвету, стилю»), и «Доставки мы не делаем» вопросом об услуге не станут."""
    if re.search(r"\bнет?\b", name, re.IGNORECASE):
        return False
    first = name.split()[0].lower().replace("ё", "е")
    word = re.search(r"[а-я]+", first)
    if word is None or re.search(r"[0-9a-z]", first):  # «3D-печать», «1С», «SEO-продвижение»
        return True
    return labels._tag(word.group(), "nomn") > 0 and labels._tag(word.group(), "PREP") < 0.5


def _service_names(text: str) -> list[str]:
    """Названия услуг: по строкам, а у текста одной строкой по знакам. Главные услуги (их строку пишет «О компании»)
    первыми. Строки, которые сами не услуга, и метки вместо имени не берем: вопрос тогда задается без услуги."""
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    first = [x for x in lines if x.startswith(PRIORITY_PREFIX)]
    lines = [x for x in lines if x not in first]
    parts = [y for x in first for y in x.removeprefix(PRIORITY_PREFIX).split(",")]
    parts += lines if len(lines) > 1 else [y for x in lines for y in re.split(r"[;,.]\s+", x)]
    out: dict[str, str] = {}
    for part in parts:
        part = " ".join(part.replace("**", "").split())[:300]  # абзац целиком разбирать незачем
        part = _BULLET.sub("", _BULLET.sub("", part))
        if _NOT_NAME.match(part):
            continue
        name = _NAME_END.split(_PRICE_TAIL.sub("", part), maxsplit=1)[0].strip(" «»\"'.,-—–[]")
        if (3 <= len(name) <= SERVICE_MAX and re.search(r"[^\W\d_]{3}", name) and not labels.LABEL.search(name)
                and _is_name(name)):
            out.setdefault(name.casefold(), name[0].upper() + name[1:])
    return list(out.values())


def _known(text: str) -> dict[str, list[frozenset]]:
    """{вид сведения: [слова каждого такого сведения брифа]}."""
    text = text.replace("₽", " руб ")  # norm оставляет одни слова, и знак рубля пропал бы
    prices = {tv.norm(x) for x in tv.section(text, "Цены") if re.search(r"\d", x)}
    out: dict[str, list[frozenset]] = {kind: [] for kind in KINDS}
    for sentence, fact in tv.facts(text):
        guarantee = "гаранти" in fact
        kinds = {"price": _MONEY.search(fact) or any(sentence in x for x in prices) and re.search(r"\d", fact),
                 "term": not guarantee and _TERM.search(fact), "case": _told_case(fact), "guarantee": guarantee,
                 "faq": sentence != fact}
        for kind, yes in kinds.items():
            if yes:
                out[kind].append(stemset(sentence))
    return out


def questions(facts: Facts, need: int | None = None) -> tuple[str, ...]:
    """До пяти вопросов: сначала виды сведений, которых в брифе нет совсем, потом услуги, о которых этого не сказано,
    потом то же подробнее. Услуги чередуются, чтобы не спрашивать все об одной."""
    lack = QUESTIONS_MAX if need is None else math.ceil((need - facts.enough) / tv.QUOTE_TOPICS)
    known, names = _known(facts.text), _service_names(facts.services) or [""]
    words = {name: stemset(name) for name in names}
    every = frozenset().union(*words.values())

    def told(kind: str, name: str) -> bool:
        """О виде сведения сказано у этой услуги или сразу обо всех: ни одна услуга не названа."""
        return any(x & words[name] or not x & every for x in known[kind])

    kinds = list(KINDS)
    pairs = [(kind, names[(i + turn) % len(names)]) for turn in range(len(names)) for i, kind in enumerate(kinds)]
    absent = [(kind, names[i % len(names)]) for i, kind in enumerate(k for k in kinds if not known[k])]
    rest = sorted((p for p in pairs if not told(*p)), key=lambda p: not known[p[0]])
    order = [(k, n, 0) for k, n in [*absent, *rest]] + [(k, n, 1) for k, n in pairs]
    asked = dict.fromkeys(("%s: %s" % (name, KINDS[kind][more])) if name else KINDS[kind][more][0].upper()
                          + KINDS[kind][more][1:] for kind, name, more in order)
    return tuple(asked)[:min(QUESTIONS_MAX, max(QUESTIONS_MIN, lack))]
