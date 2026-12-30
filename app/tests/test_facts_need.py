"""Хватит ли фактов клиента на оплаченные статьи (facts_need): счет, сверка с правилом набора, вопросы, повтор."""
import random
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, update
from test_client_asks import codes, group, kuhni, send  # noqa: F401 - фикстура
from test_client_stage import make

from echo_api import brief, client_asks, facts_need, labels, service_package, strategy_next
from echo_api import topic_value as tv
from echo_api.models import (
    AuditLog,
    Brief,
    Client,
    CompanyProfileChange,
    CompanyProfileDraft,
    CompanyProfileRun,
    ServicePackage,
    Site,
    StrategyTopicSet,
    now,
)

TWO = {"company": "Кухни на заказ", "services": "Кухни\nШкафы", "regions": "Тверь",
       "experience": "Замер занимает два рабочих дня.", "facts": "Доставка по городу бесплатно всем."}
SEVEN = " ".join("Сведение компании номер %s подтверждено." % x for x in
                 ("один", "два", "три", "четыре", "пять", "шесть", "семь"))


def facts_of(**data):
    text = brief.public_text(data)
    return facts_need.Facts(text, brief.hidden_fields(data)["services"], True, None)


# ---------- счет ----------

POOL = ["Замер занимает два рабочих дня.", "Замер занимает два рабочих дня.", "замер занимает два рабочих",
        "Гарантия пять лет.",
        "Гарантия пять лет на петли и фасады.", "Да, бесплатно.", "Сколько длится монтаж кухни? Обычно 2 дня.",
        "Обычно 2 дня.",
        "Монтаж платный? Да.", "Не обещать скидку на фасады.", "Доставка 1 500 руб за рейс.", "Доставка 11 500 "
                                                                                              "руб за рейс.",
        "Поставили «Бриз» с фильтром в кухню.", "Гарантия.", "Работаем с 2011 года в одном цехе."]


def raw_quotes(lines):
    """Те же слова в виде брифа: вопрос отличает от ответа только знак вопроса."""
    return ["Данные компании: «%s»; таблица сроков до установки" % x.strip().rstrip(".")
            for x in lines for _ in range(4)]


@pytest.mark.parametrize("seed", range(40))
def test_count_is_the_rule_of_the_topic_set(seed):
    """Сколько насчитал сервер, столько тем и проходит topic_value.problems: ни одной больше."""
    random.seed(seed)
    lines = random.sample(POOL, random.randint(0, len(POOL)))
    text = brief.public_text({"services": "Кухни", "experience": "\n".join(lines[::2]),
                              "facts": "\n".join(lines[1::2])})
    assets = sorted(raw_quotes(lines), key=lambda a: -len(a.split())) + ["Общая тема: чек-лист подготовки стены"] * 9
    assert len(assets) - len(tv.problems(assets, text)) == tv.capacity(text)
    random.shuffle(assets)
    assert len(assets) - len(tv.problems(assets, text)) <= tv.capacity(text)


def test_examples_of_the_task():
    assert facts_of(**TWO).enough == 11 and facts_of().enough == 5
    assert facts_of(experience=TWO["experience"] + " " + TWO["facts"] + " " + SEVEN).enough == 32


# ---------- вопросы ----------

def test_questions_start_with_what_is_missing():
    asked = facts_need.questions(facts_of(services="Кухни"), 30)
    assert [q.split(": ")[1][:12] for q in asked] == [
        "от какой сум", "сколько врем", "расскажите о", "какую гарант", "о чем чаще в"]
    told = dict(services="1. Кухни на заказ;\n2) 3D-печать, быстро", price_note="Кухни от 100 000 руб за комплект",
                facts="Гарантия на все пять лет")
    asked = facts_need.questions(facts_of(**told), 30)
    assert asked[0].startswith("Кухни на заказ: сколько времени") and asked[1].startswith(
        "3D-печать: расскажите один случай")
    # цена кухонь известна, цена печати нет; гарантия сказана обо всех услугах сразу
    assert any(q.startswith("3D-печать: от какой суммы") for q in asked)
    assert not any("гарантию" in q or q.startswith("Кухни на заказ: от какой") for q in asked)


@pytest.mark.parametrize(("data", "need", "count"), [
    ({}, 30, 5), ({}, None, 5), ({"services": "Кухни"}, 6, 3), ({"services": "Кухни"}, 17, 4),
    ({"services": "Кухни"}, 18, 5)])
def test_questions_are_few_and_different(data, need, count):
    asked = facts_need.questions(facts_of(**data), need)
    assert len(asked) == len(set(asked)) == count and all(q[0].isupper() and q.endswith("?") for q in asked)


def test_everything_told_asks_for_more():
    data = {"services": "Кухни", "price_note": "Кухни от 100 000 руб за комплект",
            "experience": "Поставили остров без вытяжки.",
            "facts": "Срок изготовления 30 дней. Гарантия на петли пять лет.\nНужен ли замер? Да, он бесплатный"}
    asked = facts_need.questions(facts_of(**data), 30)
    assert "Кухни: расскажите еще один случай" in asked[2] and "что входит в цену" in asked[0]


def test_guarantee_is_not_a_term_of_work():
    asked = facts_need.questions(facts_of(services="Кухни", facts="Гарантия на все 12 месяцев"), 30)
    assert any("сколько времени" in q for q in asked) and not any("гарантию" in q for q in asked)


def test_names_and_long_text_do_not_reach_the_questions():
    """Имена людей уходят наружу только метками (слова Кати 29.12), в вопрос не берем и метку."""
    data = {"services": "Кухни\nКонсультация Анны Смирновой\n" + "Очень длинное описание услуги " * 5}
    text = brief.hidden_fields(data)["services"]
    assert isinstance(text, str) and labels.LABEL.search(text)
    assert all(q.startswith("Кухни: ") for q in facts_need.questions(facts_of(**data), 30))


@pytest.mark.parametrize(("services", "names"), [
    # первую строку пишет сама «О компании»: главные услуги спрашиваем первыми
    ("В первую очередь: Шкафы, Столы\n- Кухни на заказ\n- шкафы", ["Шкафы", "Столы", "Кухни на заказ"]),
    ("Кухни от 100 000 руб\nСтолы — от 20 000 ₽\nСтулья 5 тыс. руб\nПолки, до 2 м", [
        "Кухни", "Столы", "Стулья", "Полки"]),
    ("**Кухни**\n### Шкафы!\n| Столы | 100 |\n1) Полки: дуб\n- [Двери](адрес)", [
        "Кухни", "Шкафы", "Столы", "Полки", "Двери"]),
    ("Наши услуги:\nhttps://x.example/uslugi\nНе делаем: ремонт"
     "\nСрок 30 дней\nЦена договорная\nГарантия год\nКухни", ["Кухни"]),
    ("Мы занимаемся ремонтом квартир, работаем с 2011 года, делаем проекты", []),
    ("Кухни на заказ. Шкафы-купе. столы", ["Кухни на заказ", "Шкафы-купе", "Столы"]),
    ("кухни, шкафы; столы", ["Кухни", "Шкафы", "Столы"]),
    # куски одной фразы, порванной по запятым, и отказы
    ("Подбор мебели по размеру, цвету, стилю и цене дома. Поиск мастеров, принимающих заказы. Подготовка смет.", [
        "Подбор мебели по размеру", "Поиск мастеров", "Подготовка смет"]),
    ("- Доставки и сборки мы не делаем.\nСборки пока нет", []), ("Доставка: пока не делаем\nКухни", ["Кухни"]),
    ("Кухни на заказ, с доставкой и установкой", ["Кухни на заказ"]),
    ("Занимаемся ремонтом, отделкой, дизайном", []), ("Ремонт квартир, домов, офисов", ["Ремонт квартир"]),
    ("Чиним телефоны, планшеты", ["Планшеты"]),
    ("SEO-продвижение\niPhone: ремонт\n1С внедрение\nВыезд мастера\nЁлки живые\nНатяжные потолки", [
        "SEO-продвижение", "IPhone", "1С внедрение", "Выезд мастера", "Ёлки живые", "Натяжные потолки"]),
    ("3D-печать\nЮридические услуги\nГарантийный ремонт\nБезналичный расчет\n12 34\n - \n", [
        "3D-печать", "Юридические услуги", "Гарантийный ремонт", "Безналичный расчет"]),
])
def test_only_names_of_services_reach_the_questions(services, names):
    assert facts_need._service_names(services) == names


def test_huge_services_do_not_hang():
    began = time.monotonic()
    assert facts_need._service_names("1 " * 50_000 + "\n" + " " * 100_000 + "от 1" * 20_000 + "\nКухни") == ["Кухни"]
    assert time.monotonic() - began < 2


@pytest.mark.parametrize(("fact", "kinds"), [
    ("Часто приезжаем на объект сами", set()), ("Приезжаем на замер за два часа", {"term"}),
    ("Работаем с мебелью из материал и металл", set()), ("Все мебели и детали наши строители собирают сами", set()),
    ("Кухни от 100 000 ₽ за комплект", {"price"}), ("Помогли семье и переделали угол кухни", {"case"}),
    ("Нужен ли замер? Да, он всегда бесплатный", {"faq"})])
def test_kind_of_a_fact_is_not_guessed_by_a_part_of_a_word(fact, kinds):
    known = facts_need._known(facts_of(facts=fact).text)
    assert {k for k, x in known.items() if x} == kinds


def test_price_told_in_the_prices_needs_a_number():
    first = [facts_need.questions(facts_of(services="Кухни", price_note=x), 30)[0] for x in (
        "Кухни от 90 тысяч за комплект", "Кухни считаем по проекту заказчика")]
    assert "от какой суммы" not in first[0] and "от какой суммы" in first[1]
    two = facts_of(services="Кухни\nСтолы", price_note="Кухни от 90 тысяч. Столы по проекту")
    asked = facts_need.questions(two, 30)
    assert "Столы: от какой суммы начинается цена и от чего она зависит?" in asked


# ---------- клиент ----------

@pytest.fixture
def paid(db, kuhni):  # noqa: F811
    """30 оплаченных статей на месяц, два факта, «О компании» подтверждено."""
    db.add_all([Brief(client_id=kuhni, data=TWO),
                CompanyProfileDraft(client_id=kuhni, host="kuhni.example", confirmed_at=now()),
                ServicePackage(client_id=kuhni, plan_title="Месяц", articles_per_month=30, term_months=1,
                               started_on=service_package.today())])
    db.commit()
    return kuhni


def write(db, cid, **data):
    db.execute(update(Brief).where(Brief.client_id == cid).values(data={**TWO, **data}))
    db.commit()
    db.expire_all()


def line(db, cid):
    db.expire_all()
    return client_asks.facts_line(db, cid)


def new_set(db, cid, at, topics=(), sha="0" * 64):
    site = db.scalar(select(Site).where(Site.client_id == cid))
    db.add(StrategyTopicSet(id=uuid.uuid4(), client_id=cid, site_id=site.id, site_url=site.url, source="model",
                            generator="тред",
                            sha256="0" * 64, brief_sha=sha, topics=list(topics), imported_at=at))
    db.commit()


def test_two_facts_are_not_enough_for_thirty_articles(web, db, paid):
    shown = line(db, paid)
    assert (shown["enough"], shown["need"], shown["wait"], shown["asked_at"]) == (11, 30, None, None)
    assert len(shown["questions"]) == 5
    assert "facts" in codes(db, paid)
    ask = client_asks.found(db, [paid])[paid][-1]
    assert list(ask.steps[:-1]) == shown["questions"] and "Имена, телефоны" in ask.steps[-1] and "голосом" in ask.why
    assert len(client_asks.message("kuhni.example", [ask])) < 1500
    card = web.get("/api/admin/clients/%s/overview" % paid).json()
    assert card["facts"] == shown
    write(db, paid, facts=TWO["facts"] + " " + SEVEN)  # девять фактов: 32 темы
    assert line(db, paid) is None and "facts" not in codes(db, paid)
    assert web.get("/api/admin/clients/%s/overview" % paid).json()["facts"] is None


def test_short_term_and_small_tariff_need_less(db, paid):
    db.execute(update(ServicePackage).values(articles_per_month=11))
    db.commit()
    assert line(db, paid) is None
    # набор пишут на месяц, а не на год
    db.execute(update(ServicePackage).values(articles_per_month=12, term_months=12))
    db.commit()
    assert line(db, paid)["need"] == 12


def test_planned_written_and_free_topics_are_covered(db, paid, monkeypatch):
    state = strategy_next.Stock(frozenset({"a"}), 12, True)
    monkeypatch.setattr(strategy_next, "stock", lambda *_: state)
    assert line(db, paid)["need"] == 18
    # тема плана без замера спроса: ее заменит действующий набор
    monkeypatch.setattr(strategy_next, "stock", lambda *_: state._replace(outdated=True))
    assert line(db, paid)["need"] == 30
    monkeypatch.setattr(strategy_next, "stock", lambda *_: state)
    sha = strategy_next.svc.cloud_brief_sha(db, paid)
    monkeypatch.setattr(strategy_next, "writable", lambda *_: frozenset("abcde"))
    new_set(db, paid, now(), sha=sha)
    assert line(db, paid)["need"] == 14  # четыре темы набора свободны, пятая уже в плане
    monkeypatch.setattr(strategy_next.svc, "_vetoes", lambda *_: {"b": {}})
    monkeypatch.setattr(strategy_next.svc, "_reviews", lambda *_: {
        "c": {"decision": "refuse"}, "d": {"decision": "new"}})
    assert line(db, paid)["need"] == 16  # отклоненные темы не напишут
    write(db, paid, goal="Больше заявок")  # набор по прежнему брифу уже не годится
    assert line(db, paid)["need"] == 18
    monkeypatch.setattr(strategy_next, "stock", lambda *_: state._replace(unwritten=19))
    assert line(db, paid) is None and "facts" not in codes(db, paid)


def test_site_and_staff_come_before_the_client(db, paid):
    assert line(db, paid)["wait"] is None
    find = CompanyProfileChange(client_id=paid, field="facts", action="add", status="pending")
    db.add(find)
    db.commit()
    assert line(db, paid)["wait"] == "finds" and "facts" not in codes(db, paid)
    find.status = "rejected"
    db.execute(update(CompanyProfileDraft).values(host="prezhniy.example"))
    db.commit()
    assert line(db, paid)["wait"] == "site" and "facts" not in codes(db, paid)
    db.execute(update(CompanyProfileDraft).values(host="kuhni.example"))
    write(db, paid, experience="", facts="")
    assert line(db, paid)["wait"] == "site" and "facts" not in codes(db, paid)  # новые правила сайт еще не читали
    site = db.scalar(select(Site.id).where(Site.client_id == paid))
    db.add(CompanyProfileRun(client_id=paid, site_id=site, host="kuhni.example", trigger="refresh", status="done",
                             extractor_version=10))
    db.commit()
    assert (line(db, paid)["wait"], line(db, paid)["enough"]) == (None, 5) and "facts" in codes(db, paid)
    db.execute(update(CompanyProfileDraft).values(confirmed_at=None))
    db.commit()
    assert line(db, paid) is None and "facts" not in codes(db, paid)


def test_neighbour_does_not_change_the_count(db, paid):
    other = make(db, "Соседи", url="https://sosedi.example")
    db.add_all([Brief(client_id=other, data={**TWO, "facts": SEVEN + " Девятый факт компании."}),
                CompanyProfileDraft(client_id=other, host="sosedi.example", confirmed_at=now()),
                CompanyProfileChange(client_id=other, field="facts", action="add", status="pending")])
    db.commit()
    assert line(db, other) is None  # тарифа нет
    assert (line(db, paid)["enough"], line(db, paid)["wait"]) == (11, None)
    assert "facts" in codes(db, paid) and "facts" not in codes(db, other)


def lit(db, cid, at):
    db.expire_all()
    return "facts" in [a["code"] for a in client_asks.briefly(db, [cid], at)[cid]]


def test_asked_again_only_after_an_answer_or_a_new_set(web, db, tg, paid):
    chat, another = group(db, paid), group(db, paid, tg=-1009999)
    assert lit(db, paid, now()) and send(web, paid, chat, ["facts"]).json() == {"result": "sent"}
    assert db.scalar(select(AuditLog.detail).where(AuditLog.action == client_asks.SEND))["facts"] == 2
    assert line(db, paid)["asked_at"]
    db.execute(update(AuditLog).values(created_at=now() - timedelta(days=200)))
    db.commit()
    assert not lit(db, paid, now()) and line(db, paid)["asked_at"]  # срока нет: ждем ответа
    for where in (chat, another):
        assert send(web, paid, where, ["facts"]).json() == {"error": "facts_asked"}
    assert send(web, paid, chat, ["sitemap"]).json() == {"result": "sent"} and len(tg.sent()) == 2
    write(db, paid, goal="Больше заявок")  # правка анкеты без новых фактов не ответ
    assert not lit(db, paid, now())
    write(db, paid, facts=TWO["facts"] + " Работаем в одном цехе с 2011 года.")
    assert lit(db, paid, now()) and line(db, paid)["asked_at"] is None
    assert send(web, paid, another, ["facts"]).json() == {"result": "sent"}
    db.execute(update(AuditLog).values(created_at=now() - timedelta(days=30)))
    db.commit()
    assert not lit(db, paid, now())
    new_set(db, paid, now() - timedelta(days=31))
    assert not lit(db, paid, now())  # набор был до вопросов
    new_set(db, paid, now() - timedelta(days=29))
    assert lit(db, paid, now()) and send(web, paid, chat, ["facts"]).json() == {"result": "sent"}


def test_question_sent_before_this_rule_waits_for_a_new_set(db, paid):
    at = now() - timedelta(days=5)
    db.add_all([AuditLog(client_id=paid, actor_role="admin", action=client_asks.SEND, created_at=at,
                         detail={"attempt": "a", "codes": ["facts"]}),
                AuditLog(client_id=paid, actor_role="admin", action=client_asks.RESULT, created_at=at,
                         detail={"attempt": "a", "result": "sent"})])
    db.commit()
    assert not lit(db, paid, now())
    new_set(db, paid, now() - timedelta(days=1))
    assert lit(db, paid, now())


def test_unconfirmed_question_returns_in_a_day(web, db, tg, paid):
    tg.on("sendRichMessage", (502, b"bad gateway"))
    assert send(web, paid, group(db, paid), ["facts"]).json() == {"result": "unknown"}
    assert not lit(db, paid, now() + timedelta(hours=23)) and lit(db, paid, now() + timedelta(hours=25))


def test_need_is_not_counted_for_those_already_asked(db, paid, monkeypatch):
    seen = []
    monkeypatch.setattr(facts_need, "short", lambda db, cid, facts: seen.append(cid))
    client_asks.briefly(db, [paid])
    monkeypatch.setattr(client_asks, "_sent", lambda *_: {paid: {"facts": client_asks.Sent(now(), True, 2)}})
    client_asks.briefly(db, [paid])
    assert seen == [paid]


def test_broken_count_does_not_break_the_card(web, db, paid, monkeypatch):
    monkeypatch.setattr(facts_need, "confirmed", lambda *_: SimpleNamespace())
    r = web.get("/api/admin/clients/%s/overview" % paid)
    assert r.status_code == 200 and r.json()["facts"] is None and r.json()["row"]["asks"] is None


def test_switched_off_site_has_no_line(web, db, paid):
    db.execute(update(Client).where(Client.id == paid).values(site_off_at=now()))
    db.commit()
    assert web.get("/api/admin/clients/%s/overview" % paid).json()["facts"] is None


def test_no_line_when_there_is_nobody_to_ask(web, db, paid):
    address = "/api/admin/clients/%s/overview" % paid
    assert web.get(address).json()["facts"]["enough"] == 11
    db.execute(update(Client).where(Client.id == paid).values(status="suspended"))
    db.commit()
    assert web.get(address).json()["facts"] is None
    db.execute(update(Client).where(Client.id == paid).values(status="active", site_off_at=now()))
    db.commit()
    assert web.get(address).json()["facts"] is None
    db.execute(update(Client).where(Client.id == paid).values(site_off_at=None, internal=True))
    db.commit()
    assert web.get(address).json()["facts"] is None


def test_small_tariff_without_facts_is_not_asked(db, paid):
    """Пять общих тем закрывают тариф: просьбу для клиентов без тарифа такой клиент не получает."""
    write(db, paid, experience="", facts="")
    site = db.scalar(select(Site.id).where(Site.client_id == paid))
    db.add(CompanyProfileRun(client_id=paid, site_id=site, host="kuhni.example", trigger="refresh", status="done",
                             extractor_version=facts_need.RULES))
    db.execute(update(ServicePackage).values(articles_per_month=5))
    db.commit()
    assert "facts" not in codes(db, paid)
    db.execute(delete(ServicePackage))
    db.commit()
    assert "facts" in codes(db, paid)


def test_need_of_one_client_does_not_break_the_list(db, paid):
    other = make(db, "Окна", url="https://okna.example")
    db.commit()
    found = client_asks.briefly(db, [other, paid])
    assert "facts" in [a["code"] for a in found[paid]] and "facts" not in [a["code"] for a in found[other]]


def test_topics_for_the_former_address_are_not_counted(db, paid, monkeypatch):
    monkeypatch.setattr(strategy_next, "writable", lambda *_: frozenset("abcde"))
    new_set(db, paid, now(), sha=strategy_next.svc.cloud_brief_sha(db, paid))
    assert line(db, paid)["need"] == 25
    db.execute(update(StrategyTopicSet).values(site_url="https://old.example"))
    db.commit()
    assert line(db, paid)["need"] == 30
