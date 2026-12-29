"""Панель контрольных вопросов к нейросетям (Issue #658, docs/AI-VISIBILITY.md, 3.1): шаблоны по брифу, проверки,
черновик, утверждение, предложения клиента, составные ключи в базе. Моделей и сети нет."""
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from echo_api import ai_answer as aa
from echo_api import ai_panel as ap
from echo_api import ai_panel_service as svc
from echo_api.models import (
    AiBrandAlias,
    AiPanel,
    AiPanelQuestion,
    AuditLog,
    Brief,
    Client,
    Site,
    now,
)

BRIEF = {"company": "ООО «Ромашка»", "services": "Диваны на заказ\nКровати\nМатрасы", "regions": "Казань, Москва",
         "competitors": "Лотос (lotos.ru)\nГвоздика\ntulip.ru"}


def make_client(db, slug="shop", url="https://shop.ru", brief=BRIEF):
    client = Client(name=slug, slug=slug)
    db.add(client)
    db.flush()
    if url:
        db.add(Site(client_id=client.id, url=url, engine="wordpress"))
    if brief is not None:
        db.add(Brief(client_id=client.id, data=dict(brief)))
    db.commit()
    return client.id


def keys(panel_rows):
    return [q.question_key for q in panel_rows]


# --- чистые функции -----------------------------------------------------------------------------------------------

def test_parse_list_cleans_bullets_and_limits():
    assert ap.parse_list("- Диваны\n* Кровати; Матрасы, Тумбы\n1) Шкафы\nдиваны", 10) == [
        "Диваны", "Кровати", "Матрасы", "Тумбы", "Шкафы"]
    assert ap.parse_list("а\nbb\n" + "я" * 200, 10) == []  # короткие и длинные (абзац) не элементы
    assert len(ap.parse_list("\n".join("Услуга %d" % i for i in range(30)), 5)) == 5
    assert ap.parse_list("В первую очередь: Шкафы, Диваны\n- Диваны\n- Тумбы", 9) == ["Шкафы", "Диваны", "Тумбы"]
    assert ap.parse_list(None, 5) == ap.parse_list(7, 5) == []


def test_parse_competitors_names_and_domains():
    got = ap.parse_competitors("Лотос (lotos.ru)\nГвоздика\nhttps://www.tulip.ru/catalog\n???\n")
    assert [(c.label, c.names, c.domains) for c in got] == [
        ("Лотос", ("Лотос",), ("lotos.ru",)), ("Гвоздика", ("Гвоздика",), ()), ("tulip.ru", (), ("tulip.ru",))]
    many = ap.parse_competitors("\n".join("Фирма%02d компания" % i for i in range(30)))
    assert len(many) == ap.MAX_COMPETITORS


@pytest.mark.parametrize("item, want", [
    ("Лотос https://vk.com/lotos", ("Лотос", ())),
    ("Лотос (vk.com/lotos)", ("Лотос", ())),
    ("Лотос: www.instagram.com/lotos?igsh=1", ("Лотос", ())),
    ("Гвоздика https://yandex.ru/maps/org/gvozdika/1", ("Гвоздика", ())),
    ("Гвоздика https://yandex.ru:443/maps/org/gvozdika/1", ("Гвоздика", ())),
    ("Гвоздика https://yandex.ru/maps/?ll=49.1,55.7&text=" + "я" * 200, ("Гвоздика", ())),  # длиннее предела элемента
    ("Гвоздика https://maps.app.goo.gl/AbC", ("Гвоздика", ())),
    ("Рынок market.yandex.ru", ("Рынок", ())),  # раздел портала: его домен был бы всем yandex.ru
    ("Тюльпан 2gis.ru/kazan/firm/7", ("Тюльпан", ())),
    ("Лотос https://vk.com/lotos мебель", ("Лотос мебель", ())),
    ("Лотос-https://vk.com/lotos", ("Лотос", ())),
    ("Лотос -vk.com/lotos", ("Лотос", ())),
    ("ВКонтакте vk.com", ("ВКонтакте", ())),
    ("Лотос vk.com/lotos lotos.ru", ("Лотос", ("lotos.ru",))),  # свой сайт рядом со страницей остается
    ("Лотос lotos.ru/katalog", ("Лотос", ("lotos.ru",))),
    ("Лотос lotosvk.com", ("Лотос", ("lotosvk.com",))),
    ("Авито https://www.avito.ru/", ("Авито", ("avito.ru",))),  # сама площадка тоже бывает конкурентом
])
def test_parse_competitors_does_not_take_a_platform_for_the_competitor_site(item, want):
    assert [(c.label, c.domains) for c in ap.parse_competitors(item)] == [want]


def test_parse_competitors_platform_links_keep_neighbours_and_skip_nameless():
    got = ap.parse_competitors("https://vk.com/lotos\nЛотос (vk.com/a), Гвоздика (2gis.ru/firm/1);Тюльпан ok.ru/t;"
                               "tulip.ru\n- t.me/x\n-vk.com/club1")
    assert [(c.label, c.domains) for c in got] == [
        ("Лотос", ()), ("Гвоздика", ()), ("Тюльпан", ()), ("tulip.ru", ("tulip.ru",))]
    got = ap.parse_competitors("Лотос  https://vk.com/lotos Гвоздика  Тюльпан")
    assert [c.label for c in got] == ["Лотос", "Гвоздика", "Тюльпан"]
    assert ap.parse_competitors(None) == ap.parse_competitors(7) == []


def test_foreign_page_on_a_platform_is_not_a_mention_of_the_competitor():
    comps = ap.parse_competitors("Лотос https://vk.com/lotos\nГвоздика https://yandex.ru/maps/org/gvozdika/1\n"
                                 "Тюльпан https://2gis.ru/kazan/firm/7\nПион pion.ru")
    urls = ["https://vk.com/other", "https://yandex.ru/maps/org/other/2", "https://2gis.ru/kazan/firm/9"]
    got = aa.analyze("Смотрите список ниже.", urls, domains=["shop.ru"], competitors=comps)
    assert got["competitors"] == [] and {r["class"] for r in got["links"]} == {"other"}
    got = aa.analyze("Советую «Лотос».", [*urls, "https://pion.ru/ceny"], domains=["shop.ru"], competitors=comps)
    assert got["competitors"] == [{"label": "Лотос", "via": ["name"]}, {"label": "Пион", "via": ["link"]}]


def test_generate_fifteen_general_and_five_branded_without_the_brand_in_general():
    inp = ap.PanelInputs(domain="shop.ru", company="ООО «Ромашка»", services=["Диваны на заказ", "Кровати"],
                         regions=["Казань", "Москва"])
    questions, notes = ap.generate(inp)
    assert [q.kind for q in questions].count("general") == 15 and [q.kind for q in questions].count("branded") == 5
    assert [q.key for q in questions] == ["g%02d" % i for i in range(1, 16)] + ["b01", "b02", "b03", "b04", "b05"]
    assert len({q.text for q in questions}) == 20
    assert ap.generate(inp)[0] == questions  # детерминированно: те же ключи и тексты
    forbidden = ap.forbidden_forms(["ООО «Ромашка»"], ["shop.ru"])
    for q in questions:
        assert ap.leaks(q.text, forbidden) == (q.kind == "branded"), q
        assert 12 <= len(q.text) <= 300
    assert all("Казань" in q.text or "Москва" in q.text for q in questions if q.kind == "general")
    assert not ap.validate(questions, ["ООО «Ромашка»"], ["shop.ru"])


def test_generate_skips_services_with_the_brand_domain_or_personal_data():
    services = ["Услуги студии Ромашка", "Кровати", "shop.ru заказ", "Звоните 8 (900) 123-45-67"]
    inp = ap.PanelInputs(domain="shop.ru", company="Ромашка", services=services, regions=["Казань"])
    questions, notes = ap.generate(inp)
    assert {q.topic for q in questions if q.kind == "general"} == {"Кровати"} and notes.count("service_skipped") == 3
    with pytest.raises(ap.PanelError) as err:
        ap.generate(ap.PanelInputs(domain="shop.ru", company="Ромашка", services=["Ромашка"]))
    assert err.value.code == "brief_incomplete"
    no_company, _ = ap.generate(ap.PanelInputs(domain="shop.ru", services=["Кровати"]))
    assert [q.key for q in no_company if q.kind == "branded"] == ["b05"]  # только по домену
    no_region, _ = ap.generate(ap.PanelInputs(domain="shop.ru", company="Ромашка", services=["Кровати"]))
    assert all("регионе" not in q.text for q in no_region)


def test_leaks_catches_case_forms_and_ignores_short_name_inside_words():
    forb = ap.forbidden_forms(["Ромашка", "Лис"], ["shop.ru", "ромашка.рф"])
    punycode = ap.dn.ascii_domain("ромашка.рф")
    for leak in ("ромашками торгуют", "Компания «РОМАШКА»", "Что известно о Ромашке-плюс", "сайт shop.ru",
                 "сайт www.SHOP.RU", "сайт " + punycode, "магазин shop онлайн", "студия Лис"):
        assert ap.leaks(leak, forb), leak
    assert not ap.leaks("Какой список выбрать", forb)  # «Лис» только целым словом
    assert not ap.leaks("Где купить в workshop формате", forb)  # «shop» только целым словом
    assert not ap.leaks("Как выбрать диван в городе", forb)


def test_validate_reports_every_rule():
    def q(key, kind, text):
        return ap.QuestionDraft(key, kind, text)

    brands, domains = ["Ромашка"], ["shop.ru"]
    base = [q("g%02d" % i, "general", "Как выбрать диван номер %d в городе?" % i) for i in range(1, 16)]
    assert ap.validate(base, brands, domains) == []

    def codes(items, **kw):
        return sorted((p["code"], p.get("key")) for p in ap.validate(items, brands, domains, **kw))

    assert codes(base[:14]) == [("few_general", None)]
    assert ("brand_in_general", "g01") in codes([q("g01", "general", "Лучшие диваны Ромашка в городе?")] + base[1:])
    assert ("brand_in_general", "g01") in codes([q("g01", "general", "Лучшие диваны на shop.ru в городе?")] + base[1:])
    assert ("address_in_text", "g01") in codes([q("g01", "general", "Лучшие диваны на other.ru в городе?")] + base[1:])
    assert ("pii", "g01") in codes([q("g01", "general", "Позвоните 8 (900) 123-45-67 про диваны?")] + base[1:])
    assert ("duplicate_text", "g02") in codes([base[0], q("g02", "general", base[0].text)] + base[2:])
    assert ("bad_key", "G1") in codes([q("G1", "general", "Как выбрать диван в этом городе?")] + base)
    assert ("bad_key", "g01") in codes([q("g01", "general", "Как выбрать диван в этом городе?")] + base)  # повтор ключа
    assert ("bad_text_length", "g01") in codes([q("g01", "general", "Мало")] + base[1:])
    assert ("bad_text", "g01") in codes([q("g01", "general", " пробел по краям вопроса ")] + base[1:])
    assert ("bad_text", "g01") in codes([q("g01", "general", "Как выбрать​ диван в городе?")] + base[1:])
    assert ("bad_kind", "g01") in codes([q("g01", "other", "Как выбрать диван в этом городе?")] + base[1:])
    assert ("no_brand_in_branded", "b01") in codes(base + [q("b01", "branded", "Что известно об этой компании?")])
    assert codes(base + [q("b%d" % i, "branded", "Что известно о компании Ромашка %d?" % i) for i in range(6)]).count(
        ("many_branded", None)) == 1
    assert ("many_questions", None) in codes(base + [q("x%02d" % i, "general", "Как выбрать диван %d в городе?" % i)
                                                      for i in range(6)])


def test_branded_with_a_persons_name_needs_the_transfer_answer():
    base = [ap.QuestionDraft("g%02d" % i, "general", "Как выбрать диван номер %d в городе?" % i) for i in range(1, 16)]
    person = ap.QuestionDraft("b01", "branded", "Что известно о компании ИП Иванов Иван Иванович?")
    assert ("branded_pii", "b01") in [(p["code"], p.get("key")) for p in ap.validate(
        base + [person], ["ИП Иванов Иван Иванович"], ["shop.ru"])]
    assert ap.validate(base + [person], ["ИП Иванов Иван Иванович"], ["shop.ru"], transfer_ack=True) == []


# --- черновик, правка, утверждение --------------------------------------------------------------------------------

def test_draft_from_brief_has_questions_aliases_and_competitors(db):
    cid = make_client(db)
    panel = svc.start_draft(db, cid, None)
    db.commit()
    assert panel.version == 1 and panel.status == "draft" and panel.region == "Казань" and panel.locale == "ru"
    assert len(svc.questions_of(db, panel.id)) == 20
    a = svc.aliases_of(db, panel.id)
    assert a["brands"] == ["ООО «Ромашка»"] and a["domains"] == ["shop.ru"]
    assert [(c.label, c.names, c.domains) for c in a["competitors"]] == [
        ("tulip.ru", (), ("tulip.ru",)), ("Гвоздика", ("Гвоздика",), ()), ("Лотос", ("Лотос",), ("lotos.ru",))]
    assert svc.problems_of(db, panel) == []
    with pytest.raises(svc.PanelError) as err:
        svc.start_draft(db, cid, None)
    assert err.value.code == "draft_exists"


def test_draft_needs_a_site_and_a_brief_with_services(db):
    with pytest.raises(svc.PanelError) as err:
        svc.start_draft(db, make_client(db, "nosite", url=None), None)
    assert err.value.code == "no_site"
    with pytest.raises(svc.PanelError) as err:
        svc.start_draft(db, make_client(db, "nobrief", brief=None), None)
    assert err.value.code == "brief_incomplete"
    with pytest.raises(svc.PanelError) as err:
        svc.start_draft(db, make_client(db, "badsite", url="http://10.0.0.1"), None)
    assert err.value.code == "bad_site"


def test_approve_supersedes_and_next_draft_keeps_keys_and_aliases(db):
    cid = make_client(db)
    first = svc.start_draft(db, cid, None)
    svc.edit_question(db, cid, "g01", text="Как выбрать диван в вашем городе и на что смотреть?")
    svc.approve(db, cid, None)
    db.commit()
    assert svc.approved(db, cid).id == first.id and svc.draft(db, cid) is None
    second = svc.start_draft(db, cid, None)
    db.commit()
    assert second.version == 2
    assert keys(svc.questions_of(db, second.id)) == keys(svc.questions_of(db, first.id))
    assert svc.aliases_of(db, second.id)["brands"] == ["ООО «Ромашка»"]
    svc.edit_question(db, cid, "g01", text="Как выбрать диван: на что смотреть в первую очередь?")
    svc.approve(db, cid, None)
    db.commit()
    db.expire_all()
    assert (first.status, second.status) == ("superseded", "approved") and first.superseded_at is not None
    # утвержденная версия не менялась: замеры ссылаются на ее формулировки
    assert db.get(AiPanelQuestion, (first.id, "g01")).text == "Как выбрать диван в вашем городе и на что смотреть?"
    assert db.get(AiPanelQuestion, (second.id, "g01")).text.startswith("Как выбрать диван: на что")


def test_approve_refuses_a_panel_that_leaks_the_brand_or_lacks_aliases(db):
    cid = make_client(db)
    svc.start_draft(db, cid, None)
    svc.edit_question(db, cid, "g03", text="Какие диваны Ромашка лучше всего покупать в городе?")
    with pytest.raises(svc.PanelError) as err:
        svc.approve(db, cid, None)
    assert err.value.code == "panel_invalid"
    assert {"code": "brand_in_general", "key": "g03"} in err.value.extra["problems"]
    svc.set_aliases(db, cid, [], ["shop.ru"], [])
    with pytest.raises(svc.PanelError) as err:
        svc.approve(db, cid, None)
    assert {"code": "no_brand"} in err.value.extra["problems"]
    svc.set_aliases(db, cid, ["Ромашка"], [], [])
    with pytest.raises(svc.PanelError) as err:
        svc.approve(db, cid, None)
    assert {"code": "no_domain"} in err.value.extra["problems"]
    assert svc.approved(db, cid) is None


def test_edit_add_remove_and_alias_validation(db):
    cid = make_client(db)
    svc.start_draft(db, cid, None)
    for bad in ("", "x", " пробел по краям вопроса ", "я" * 301, 5):
        with pytest.raises(svc.PanelError):
            svc.edit_question(db, cid, "g01", text=bad)
    with pytest.raises(svc.PanelError) as err:
        svc.edit_question(db, cid, "g01", kind="other")
    assert err.value.code == "bad_kind"
    with pytest.raises(svc.PanelError) as err:
        svc.edit_question(db, cid, "nope", text="Как выбрать диван в этом городе?")
    assert err.value.code == "question_not_found"
    row = svc.add_question(db, cid, "Как выбрать матрас для детской комнаты?", "general", "Матрасы")
    assert row.question_key == "x01" and row.position == 21
    assert svc.add_question(db, cid, "Как выбрать кровать для детской комнаты?", "general").question_key == "x02"
    svc.edit_question(db, cid, "x01", topic=None)
    assert db.get(AiPanelQuestion, (row.panel_id, "x01")).topic is None
    svc.remove_question(db, cid, "x02")
    with pytest.raises(svc.PanelError):
        svc.remove_question(db, cid, "x02")
    for _ in range(9):
        svc.add_question(db, cid, "Как выбрать кровать для детской комнаты?", "general")
    with pytest.raises(svc.PanelError) as err:
        svc.add_question(db, cid, "Как выбрать кровать для детской комнаты?", "general")
    assert err.value.code == "too_many_questions"
    for brands, domains, comps, code in [
        (["ИП"], ["shop.ru"], [], "alias_short"), (["ООО"], ["shop.ru"], [], "alias_org"),
        (["Ромашка"], ["не домен"], [], "bad_domain"), ([5], ["shop.ru"], [], "alias_bad"),
        (["Ромашка"], ["shop.ru"], [{"label": "Л"}], "bad_competitor"),
        (["Ромашка"], ["shop.ru"], [{"label": "Л", "names": ["Лотос"]}, {"label": "Л", "domains": ["a.ru"]}],
         "bad_competitor"),
        (["Ромашка"], ["shop.ru"], [{"label": "Л", "names": ["ИП"]}], "bad_competitor"),
    ]:
        with pytest.raises(svc.PanelError) as err:
            svc.set_aliases(db, cid, brands, domains, comps)
        assert err.value.code == code, (brands, domains, comps)
    svc.set_aliases(db, cid, ["Ромашка", "Romashka", "Ромашка"], ["Пример.РФ", "shop.ru"],
                    [{"label": "Лотос", "names": ["Лотос"], "domains": ["LOTOS.ru"]}], transfer_ack=True)
    a = svc.aliases_of(db, svc.draft(db, cid).id)
    assert a["brands"] == ["Romashka", "Ромашка"] and a["domains"] == ["shop.ru", "xn--e1afmkfd.xn--p1ai"]
    assert a["competitors"] == [svc.aa.Competitor("Лотос", ("Лотос",), ("lotos.ru",))]
    assert svc.draft(db, cid).transfer_ack is True


def test_discard_draft_keeps_the_approved_panel(db):
    cid = make_client(db)
    svc.start_draft(db, cid, None)
    svc.approve(db, cid, None)
    svc.start_draft(db, cid, None)
    svc.discard_draft(db, cid)
    db.commit()
    assert svc.draft(db, cid) is None and svc.approved(db, cid).version == 1
    assert db.scalar(select(AiPanel.id).where(AiPanel.version == 2)) is None
    with pytest.raises(svc.PanelError):
        svc.discard_draft(db, cid)


def test_client_suggestion_is_checked_stored_and_changes_nothing(db):
    cid = make_client(db)
    with pytest.raises(svc.PanelError) as err:
        svc.suggest(db, cid, None, "g01", "Как выбрать диван для маленькой кухни?")
    assert err.value.code == "no_panel"
    svc.start_draft(db, cid, None)
    svc.approve(db, cid, None)
    db.commit()
    before = svc.client_view(db, cid)["panel"]["questions"][0]["text"]
    for text_, code in [("Мало", "bad_text_length"),
                        ("Какие диваны Ромашка лучше всего покупать в городе?", "brand_in_general"),
                        ("Позвоните 8 (900) 123-45-67 про диваны?", "pii")]:
        with pytest.raises(svc.PanelError) as err:
            svc.suggest(db, cid, None, "g01", text_)
        assert err.value.code == code
    with pytest.raises(svc.PanelError) as err:
        svc.suggest(db, cid, None, "zz", "Как выбрать диван для маленькой кухни?")
    assert err.value.code == "question_not_found"
    svc.suggest(db, cid, None, "g01", "Как выбрать диван для маленькой кухни?")
    db.commit()
    view = svc.client_view(db, cid)["panel"]
    first = view["questions"][0]
    assert first["text"] == before and first["suggestion"].startswith("Как выбрать диван для")
    log = db.scalars(select(AuditLog).where(AuditLog.action == "ai_panel.suggest")).one()
    assert log.detail == {"key": "g01"} and "диван" not in str(log.detail)  # в журнале только ключ
    # одно предложение на вопрос: новое заменяет прежнее; в сутки не больше предела
    for i in range(svc.SUGGESTION_MAX_PER_DAY):
        try:
            svc.suggest(db, cid, None, "g02", "Как выбрать кровать для комнаты номер %d?" % i)
        except svc.PanelError as exc:
            assert exc.code == "rate_limited" and i == svc.SUGGESTION_MAX_PER_DAY - 1
    # предложение к выбранному вопросу не попадает в следующую версию само
    nxt = svc.start_draft(db, cid, None)
    assert all(q.suggested_text is None for q in svc.questions_of(db, nxt.id))


def test_views_hide_aliases_and_competitors_from_the_client(db):
    cid = make_client(db)
    svc.start_draft(db, cid, None)
    svc.approve(db, cid, None)
    db.commit()
    client_side = str(svc.client_view(db, cid))
    for secret in ("Лотос", "lotos.ru", "tulip.ru", "brief_sha", "brands", "competitors", "domains", "transfer_ack"):
        assert secret not in client_side, secret
    admin = svc.admin_view(db, cid)
    assert admin["approved"]["brands"] == ["ООО «Ромашка»"] and admin["draft"] is None and admin["versions"] == 1
    assert svc.client_view(db, make_client(db, "other", url="https://other.ru")) == {"panel": None}


# --- ключи и ограничения базы -------------------------------------------------------------------------------------

def test_database_allows_one_approved_and_one_draft_per_client(db):
    cid = make_client(db)
    site_id = db.scalar(select(Site.id).where(Site.client_id == cid))

    def add(version, status, approved=False):
        db.add(AiPanel(client_id=cid, site_id=site_id, version=version, status=status,
                       approved_at=now() if approved else None))
        db.flush()

    add(1, "approved", True)
    for version, status, approved in [(2, "approved", True), (1, "superseded", True)]:
        with pytest.raises(IntegrityError):
            add(version, status, approved)
        db.rollback()
        db.add(AiPanel(client_id=cid, site_id=site_id, version=1, status="approved", approved_at=now()))
        db.flush()
    add(3, "draft")
    with pytest.raises(IntegrityError):
        add(4, "draft")
    db.rollback()


def test_database_refuses_inconsistent_panel_rows_and_foreign_clients(db):
    a, b = make_client(db, "a", "https://a.ru"), make_client(db, "b", "https://b.ru")
    site_a = db.scalar(select(Site.id).where(Site.client_id == a))
    with pytest.raises(IntegrityError):  # черновик с датой утверждения
        db.add(AiPanel(client_id=a, site_id=site_a, version=1, status="draft", approved_at=now()))
        db.flush()
    db.rollback()
    with pytest.raises(IntegrityError):  # сайт чужого клиента
        db.add(AiPanel(client_id=b, site_id=site_a, version=1, status="draft"))
        db.flush()
    db.rollback()
    panel = svc.start_draft(db, a, None)
    db.commit()
    for obj in (AiPanelQuestion(panel_id=panel.id, client_id=b, question_key="z01", kind="general",
                                text="Как выбрать диван в этом городе?", position=1),
                AiBrandAlias(panel_id=panel.id, client_id=b, kind="brand", value="Ромашка")):
        with pytest.raises(IntegrityError):  # строка панели клиента A под клиентом B
            db.add(obj)
            db.flush()
        db.rollback()
    for bad in (dict(question_key="BAD KEY", kind="general"), dict(question_key="z01", kind="other"),
                dict(question_key="z01", kind="general", position=0),
                dict(question_key="z01", kind="general", text="")):
        values = dict(panel_id=panel.id, client_id=a, text="Как выбрать диван в этом городе?", position=1)
        values.update(bad)
        with pytest.raises(IntegrityError):
            db.add(AiPanelQuestion(**values))
            db.flush()
        db.rollback()
    with pytest.raises(IntegrityError):  # у конкурента нужна метка, у клиента ее нет
        db.add(AiBrandAlias(panel_id=panel.id, client_id=a, kind="competitor_name", value="Лотос"))
        db.flush()
    db.rollback()
    with pytest.raises(IntegrityError):
        db.add(AiBrandAlias(panel_id=panel.id, client_id=a, kind="brand", value="Ромашка 2", label="x"))
        db.flush()
    db.rollback()


def test_deleting_the_client_removes_the_whole_panel(db):
    cid = make_client(db)
    panel = svc.start_draft(db, cid, None)
    svc.approve(db, cid, None)
    db.commit()
    db.execute(text("DELETE FROM client WHERE id = :c"), {"c": cid})
    db.commit()
    assert db.scalar(select(AiPanel.id).where(AiPanel.client_id == cid)) is None
    for table in ("ai_panel_question", "ai_brand_alias"):
        assert db.scalar(text("SELECT count(*) FROM %s WHERE panel_id = :p" % table), {"p": panel.id}) == 0, table


def test_hyphenated_domain_label_is_forbidden_in_general_questions():
    """Лида: lida-ai.ru, название «Лида»; «Lida-AI» и «lida ai» это подсказка названия (приемка PR 668)."""
    cases = (("lida-ai.ru", "Лида", ["Что умеет сервис Lida-AI для бизнеса?", "Чем хорош lida ai в работе?",
                                      "Что такое LidaAI и lida_ai?"]),
             ("echo-ai.tech", "Echo AI", ["Чем полезен echo-ai для сайта?", "Как работает Echo-AI?"]))
    for domain, name, bad in cases:
        forb = ap.forbidden_forms([name], [domain])
        for question in bad:
            assert ap.leaks(question, forb), question
        assert not ap.leaks("Какие сервисы помогают бизнесу получать клиентов из нейросетей?", forb)
