"""Черновик «О компании», чистые функции (пакет П2, решение 935, docs/COMPANY-PROFILE.md, разделы 5.3, 5.4, 6.3, 8.2).
Факты поддельные по контракту 8.1 (извлечение пакета П1 здесь не нужно)."""
import copy

import pytest

from echo_api import company_draft as cd


def fact(field, value, quotes=None, path="/", status="found", sensitive=False, group=None, kind="x", title="Стр"):
    return {"field": field, "kind": kind, "value": value, "quotes": [value] if quotes is None else quotes,
            "page_path": path, "page_title": title, "rule": "r", "sensitive": sensitive, "status": status,
            "group_key": group}


FACTS = [
    fact("company", "Монтаж вентиляции для складов и цехов", path="/o-kompanii"),
    fact("company", "Вентиляция под ключ", path="/"),
    fact("services", "Монтаж приточной вентиляции", path="/uslugi"),
    fact("services", "Обслуживание вентиляции", path="/uslugi"),
    fact("regions", "Челябинск", path="/kontakty"),
    fact("regions", "Екатеринбург", path="/kontakty"),
    fact("price_note", "Монтаж: от 7 500 руб за точку", ["Монтаж: от 7 500 руб за точку"], path="/ceny",
         sensitive=True, group="монтаж"),
    fact("experience", "с 2010 года", ["Работаем с 2010 года"], path="/o-kompanii", sensitive=True),
    fact("audience", "Компании", ["для бизнеса и складов"], status="suggested", path="/"),
    fact("tone", "Спокойно и по делу", ["Мы делаем работу в срок"], status="suggested", path="/"),
]


def items(data, field):
    return [i for i in data["fields"][field] if cd.visible(i)]


def test_build_from_facts_statuses_and_single_fields():
    data = cd.build(FACTS, {}, None, {}, version=1, host="vent.example", origin="https://vent.example")
    company = items(data, "company")
    assert len(company) == 1 and company[0]["text"] == "Монтаж вентиляции для складов и цехов"
    assert company[0]["alternatives"][0]["text"] == "Вентиляция под ключ"  # другие варианты с сайта
    assert [i["text"] for i in items(data, "services")] == ["Монтаж приточной вентиляции", "Обслуживание вентиляции"]
    assert all(i["status"] == "found" and i["origin"] == "site" and i["added_version"] == 1
               for i in items(data, "services"))
    price = items(data, "price_note")[0]
    assert price["status"] == "found" and price["sensitive"] and price["sources"][0]["quotes"]
    aud = items(data, "audience")[0]
    assert aud["status"] == "suggested" and aud["origin"] == "system"
    assert cd.required_missing(data) == []
    assert all(i["status"] != "confirmed" for f in cd.PROFILE_FIELDS for i in items(data, f))  # статус ставит служба


@pytest.mark.parametrize("bad,expect", [
    (fact("price_note", "от 9 000 руб", ["от 9 000 руб"], sensitive=True, status="suggested"), "needs_input"),
    (fact("price_note", "от 9 000 руб", ["от 9 000 руб"], status="suggested"), "needs_input"),  # без флага П1
    (fact("experience", "более 20 лет", ["Опыт более 15 лет"]), "needs_input"),  # чувствительно по полю
    (fact("experience", "более 15 лет", [], sensitive=True), "needs_input"),  # без цитаты не «найдено»
    (fact("experience", "более 20 лет", ["Опыт более 15 лет"], sensitive=True), "needs_input"),  # число не из цитаты
    (fact("services", "Монтаж", [], status="found"), "needs_input"),
    (fact("services", "Монтаж", status="weird"), "needs_input"),
])
def test_invariants_sensitive_never_suggested_and_found_needs_quotes(bad, expect):
    got = cd.facts_to_items([bad], 1)[bad["field"]]
    assert got[0]["status"] == expect


@pytest.mark.parametrize("bad", [
    fact("company", "Звоните +7 912 345-67-89"),
    fact("company", "Пишите на info@vent.example"),
    fact("services", "Монтаж", ["Директор Иван Петрович Сидоров"]),
    fact("bogus", "x"),
    fact("services", "Монтаж", path="uslugi"),  # путь не от корня
    fact("services", "Монтаж", path="/unsubscribe/ivan@vent.example"),  # путь с данными посетителя
    fact("services", "Монтаж", path="/zakaz/12345678"),
    {"field": "services"},
    "строка",
])
def test_pii_and_malformed_facts_are_dropped(bad):
    got = cd.facts_to_items([bad], 1)
    assert all(not v for v in got.values())


def test_title_with_pii_is_replaced_not_the_fact():
    got = cd.facts_to_items([fact("services", "Монтаж", title="Иван Петрович Сидоров")], 1)["services"]
    assert got[0]["sources"][0]["page_title"] is None and got[0]["text"] == "Монтаж"


def test_price_conflict_is_needs_input_with_both_quotes():
    facts = [fact("price_note", "Монтаж от 7 500 руб", path="/ceny", sensitive=True, group="монтаж"),
             fact("price_note", "Монтаж от 9 000 руб", path="/montazh", sensitive=True, group="монтаж")]
    got = cd.facts_to_items(facts, 1)["price_note"]
    assert len(got) == 1 and got[0]["status"] == "needs_input"
    assert [o["quote"] for o in got[0]["conflict"]] == ["Монтаж от 7 500 руб", "Монтаж от 9 000 руб"]
    data = {"fields": {"price_note": got}}
    assert cd.render(data, {})["price_note"] == ""  # не пишется, пока клиент не выбрал
    data, _a, _b = cd.apply_ops(data, {}, {}, [{"op": "resolve", "field": "price_note", "item_id": got[0]["id"],
                                                 "value": "1"}])
    assert cd.render(data, {})["price_note"] == "Монтаж от 9 000 руб"
    assert data["fields"]["price_note"][0]["sources"][0]["page_path"] == "/montazh"


def test_overlay_keeps_client_work_and_reuses_shown_items():
    data = cd.build(FACTS, {}, None, {}, version=1, host="h")
    svc_ids = [i["id"] for i in items(data, "services")]
    data, _a, _b = cd.apply_ops(data, {}, {}, [
        {"op": "set_text", "field": "services", "item_id": svc_ids[0], "value": "Монтаж вентиляции под ключ"},
        {"op": "remove", "field": "services", "item_id": svc_ids[1]},
        {"op": "add", "field": "services", "value": "Проектирование"},
    ])
    later = FACTS + [fact("services", "Чистка воздуховодов", path="/uslugi")]
    new, changed = cd.overlay(data, later, 2)
    assert changed
    texts = [i["text"] for i in items(new, "services")]
    # исправленное и убранное клиентом с сайта не возвращается, новое с сайта добавляется в конец
    assert texts == ["Монтаж вентиляции под ключ", "Проектирование", "Чистка воздуховодов"]
    regions = items(new, "regions")
    assert [r["added_version"] for r in regions] == [1, 1]  # то же значение: показанное остается показанным
    chist = next(i for i in items(new, "services") if i["text"] == "Чистка воздуховодов")
    assert chist["added_version"] == 2
    same, changed = cd.overlay(new, later, 3)
    assert not changed and same == new


def test_overlay_skips_confirmed_fields_and_brief_is_one_item():
    data = cd.build(FACTS, {"services": "Монтаж\nОбслуживание"}, None, {}, version=1, host="h")
    assert [(i["origin"], i["status"]) for i in data["fields"]["services"]] == [("brief", "confirmed")]
    assert cd.render(data, {})["services"] == "Монтаж\nОбслуживание"  # текст анкеты не переписывается


def confirmed(data):
    for f in cd.PROFILE_FIELDS:
        for i in data["fields"][f]:
            if i["status"] != "needs_input":
                i["status"] = "confirmed"
    return data


def test_diff_add_replace_remove_and_never_remove_client_or_brief():
    data = confirmed(cd.build(FACTS, {"facts": "Своя гарантия"}, None, {}, version=1, host="h"))
    data, _a, _b = cd.apply_ops(data, {}, {}, [{"op": "add", "field": "services", "value": "Проектирование"}])
    data = confirmed(data)
    again = [f for f in FACTS if f["value"] != "Обслуживание вентиляции" and f["field"] != "price_note"] + [
        fact("services", "Чистка воздуховодов", path="/uslugi"),
        fact("price_note", "Монтаж: от 8 000 руб за точку", path="/ceny", sensitive=True, group="монтаж")]
    got = cd.diff(data, again, {"/uslugi", "/ceny", "/", "/o-kompanii", "/kontakty"})
    acts = {(c["field"], c["action"], c["new_text"] or c["old_text"]) for c in got}
    assert ("services", "add", "Чистка воздуховодов") in acts
    assert ("price_note", "replace", "Монтаж: от 8 000 руб за точку") in acts
    assert ("services", "remove", "Обслуживание вентиляции") in acts
    assert not any(c["action"] == "remove" and c["old_text"] in ("Проектирование", "Своя гарантия") for c in got)
    # страница не прочитана заново (предел обхода): убрать не предлагаем
    got = cd.diff(data, again, {"/ceny"})
    assert not any(c["action"] == "remove" and c["field"] == "services" for c in got)
    # отклоненное с тем же текстом не повторяется
    sig = cd.change_signature("services", "add", None, "Чистка воздуховодов")
    got = cd.diff(data, again, set(), rejected=frozenset({sig}))
    assert not any(c["new_text"] == "Чистка воздуховодов" for c in got)


def test_full_list_of_answers_is_no_reason_to_remove_one():
    """Правило берет до восьми вопросов: девятый мог остаться на сайте, просто не вошел."""
    names = ("монтаж", "доставка", "замер", "сборка", "ремонт", "склад", "краска", "дерево", "стекло")

    def answers(some):
        return [{**fact("facts", "Быстро ли %s? Мы успеем за 9 дней" % n, path="/faq"), "rule": "faq_answer"}
                for n in some]

    data = confirmed(cd.build(answers(names[1:]), {}, None, {}, version=1, host="h"))
    assert [c["action"] for c in cd.diff(data, answers(names[:8]), {"/faq"})] == ["add"]
    assert [c["action"] for c in cd.diff(data, answers(names[:7]), {"/faq"})] == ["add", "remove", "remove"]


def test_diff_does_not_offer_to_remove_a_value_the_client_edited():
    """Основание удаления всегда равно тексту элемента: правка клиента снимает и «с сайта», и «подтверждено»."""
    data = confirmed(cd.build([fact("services", "Монтаж", path="/uslugi")], {}, None, {}, version=1, host="h"))
    item = items(data, "services")[0]
    assert [c["old_text"] for c in cd.diff(data, [], {"/uslugi"}) if c["field"] == "services"] == ["Монтаж"]
    data, _a, _b = cd.apply_ops(data, {}, {}, [{"op": "set_text", "field": "services", "item_id": item["id"],
                                                "value": "Монтаж под ключ"}])
    assert not [c for c in cd.diff(data, [], {"/uslugi"}) if c["field"] == "services"]


def test_diff_skips_text_already_in_old_brief():
    data = cd.build([], {"services": "Монтаж приточной вентиляции, обслуживание"}, None, {}, version=1, host="h")
    got = cd.diff(data, [fact("services", "Монтаж приточной вентиляции")], {"/"})
    assert got == []


def test_render_is_deterministic_with_priority_and_answers():
    data = cd.build(FACTS, {}, None, {}, version=1, host="h", origin="https://h")
    s = items(data, "services")
    r_ = items(data, "regions")
    data, answers, _ = cd.apply_ops(data, {}, {}, [
        {"op": "choose", "field": cd.Q_SERVICES, "value": s[1]["id"]},
        {"op": "choose", "field": cd.Q_REGIONS, "value": "%s,all_russia" % r_[1]["id"]},
        {"op": "choose", "field": cd.Q_GOAL, "value": "leads,calls"},
        {"op": "choose", "field": cd.Q_AVOID, "value": "no_prices"},
        {"op": "set_text", "field": cd.Q_AVOID, "value": "Не писать про конкурентов"},
        {"op": "choose", "field": cd.Q_AUDIENCE, "value": "business,private"},
        {"op": "add", "field": "sources", "value": "/o-kompanii"},
    ])
    text = cd.render(data, answers)
    assert text["services"] == ("В первую очередь: Обслуживание вентиляции\n- Обслуживание вентиляции\n"
                                "- Монтаж приточной вентиляции")
    assert text["regions"] == "Екатеринбург, Челябинск, Вся Россия"  # выбор задает порядок, невыбранное остается
    assert text["goal"] == "Больше заявок с сайта, Больше звонков"
    assert text["banned_words"] == "Не называть цены\nНе писать про конкурентов"
    assert text["audience"] == "Частных клиентов, Компании"  # предложенный элемент снят выбором
    assert text["price_note"] == "Монтаж: от 7 500 руб за точку"  # слова цитаты без своих связок
    assert text["sources"] == "https://h/o-kompanii"
    assert cd.render(data, answers) == text


def test_questions_are_five_with_preselection():
    data = cd.build(FACTS, {}, None, {}, version=1, host="h")
    qs = cd.questions(data, FACTS, {})
    assert [q["id"] for q in qs] == list(cd.QUESTIONS)
    aud = next(q for q in qs if q["id"] == cd.Q_AUDIENCE)
    assert any(o["label"] == "Компании" and o["preselected"] for o in aud["options"])  # предложено системой
    regions = next(q for q in qs if q["id"] == cd.Q_REGIONS)
    assert {o["label"] for o in regions["options"]} >= {"Челябинск", "Екатеринбург", "Вся Россия"}


@pytest.mark.parametrize("op,code", [
    ({"op": "set_text", "field": "services", "item_id": "i-nope", "value": "x"}, "item_not_found"),
    ({"op": "add", "field": "services", "item_id": "c1", "value": "x"}, "bad_value"),  # не id кабинета
    ({"op": "add", "field": "services", "item_id": "n" * 42, "value": "x"}, "bad_value"),
    ({"op": "set_text", "field": "contact_phone", "value": "x"}, "bad_value"),  # контакты не здесь
    ({"op": "drop", "field": "services"}, "bad_value"),
    ({"op": "set_text", "field": "price_note", "value": "я" * 2001}, "too_long"),
    ({"op": "choose", "field": cd.Q_GOAL, "value": "leads,hack"}, "bad_value"),
    ({"op": "choose", "field": "services", "value": "x"}, "bad_value"),
    ({"op": "rebase", "field": "services", "keep": "mine"}, "bad_value"),
    ({"op": "add", "field": "services", "value": "  "}, "bad_value"),
])
def test_bad_ops_are_errors_with_field(op, code):
    data = cd.build(FACTS, {}, None, {}, version=1, host="h")
    with pytest.raises(cd.DraftError) as e:
        cd.apply_ops(data, {}, {}, [op])
    assert e.value.code == code


def test_client_items_are_never_confirmed_by_ops():
    data = cd.build([], {}, None, {}, version=1, host="h")
    data, _a, _b = cd.apply_ops(data, {}, {}, [{"op": "add", "field": "price_note", "value": "Монтаж 5000 руб"}])
    item = data["fields"]["price_note"][0]
    assert item["origin"] == "client" and item["status"] == "suggested" and item["sensitive"]


def test_rebase_keeps_brief_or_draft():
    data = cd.build(FACTS, {}, None, {}, version=1, host="h")
    base = cd.base_of({})
    _d, _a, new_base = cd.apply_ops(data, {}, base, [{"op": "rebase", "field": "company", "keep": "draft"}],
                                    brief_data={"company": "Из анкеты"})
    assert new_base["company"] == "Из анкеты"
    d2, _a, _b = cd.apply_ops(data, {}, base, [{"op": "rebase", "field": "company", "keep": "brief"}],
                              brief_data={"company": "Из анкеты"})
    assert [i["text"] for i in d2["fields"]["company"]] == ["Из анкеты"]


def test_client_ids_from_cabinet_and_idempotent_add():
    """Раздел 8.3а: кабинет сам дает id нового элемента (n...), ссылается на него до перечитывания, повтор add после
    потерянного ответа ничего не добавляет, в том числе после удаления."""
    data = cd.build(FACTS, {}, None, {}, version=1, host="h")
    ops = [{"op": "add", "field": "services", "item_id": "nab12", "value": "Проектирование"},
           {"op": "set_text", "field": "services", "item_id": "nab12", "value": "Проектирование систем"},
           {"op": "move", "field": "services", "item_id": "nab12", "value": "0"},
           {"op": "mark_priority", "field": "services", "item_id": "nab12", "value": "1"},
           {"op": "set_text", "field": "competitors", "item_id": "nzz9", "value": "Соседняя фирма"}]
    data, _a, _b = cd.apply_ops(data, {}, {}, ops)
    first = data["fields"]["services"][0]
    assert (first["id"], first["text"], first["priority"], first["origin"]) == (
        "nab12", "Проектирование систем", True, "client")
    assert [i["id"] for i in data["fields"]["competitors"]] == ["nzz9"]
    again, _a, _b = cd.apply_ops(data, {}, {}, ops[:1])  # повтор: элемент уже есть
    assert again["fields"]["services"] == data["fields"]["services"]  # ни под тем же, ни под новым id
    removed, _a, _b = cd.apply_ops(data, {}, {}, [{"op": "remove", "field": "services", "item_id": "nab12"}])
    removed, _a, _b = cd.apply_ops(removed, {}, {}, ops[:1])
    assert [i for i in removed["fields"]["services"] if i["id"] == "nab12"][0]["hidden"]  # убранное не воскресает
    with pytest.raises(cd.DraftError) as e:  # тот же id в другом поле
        cd.apply_ops(data, {}, {}, [{"op": "add", "field": "regions", "item_id": "nab12", "value": "Тула"}])
    assert e.value.code == "bad_value"


def test_page_query_and_anchor_are_not_kept():
    got = cd.facts_to_items([fact("services", "Монтаж", path="/uslugi?utm=x#tab")], 1)["services"]
    assert got[0]["sources"][0]["page_path"] == "/uslugi"


def test_unchecked_audience_option_stays_and_can_be_returned():
    """Снятый вариант аудитории скрыт в черновике, но остается вариантом вопроса: клиент может выбрать его снова."""
    data = cd.build(FACTS, {}, None, {}, version=1, host="h")
    aud_id = items(data, "audience")[0]["id"]
    data, answers, _b = cd.apply_ops(data, {}, {}, [{"op": "choose", "field": "q_audience", "value": ""}])
    assert not items(data, "audience")
    q = next(x for x in cd.questions(data, (), answers) if x["id"] == "q_audience")
    assert {"id": aud_id, "preselected": False} == {k: v for k, v in q["options"][0].items() if k != "label"}
    data, answers, _b = cd.apply_ops(data, answers, {}, [{"op": "choose", "field": "q_audience", "value": aud_id}])
    assert [i["id"] for i in items(data, "audience")] == [aud_id]


def test_cleared_then_retyped_text_is_visible_again():
    """С3 приемки: кабинет шлет set_text тем же id при каждом вводе; пустое автосохранение скрывает элемент, следующий
    ввод его возвращает, обязательное поле не остается пустым."""
    data = cd.build(FACTS, {}, None, {}, version=1, host="h")
    comp = items(data, "company")[0]["id"]
    data, _a, _b = cd.apply_ops(data, {}, {}, [{"op": "set_text", "field": "company", "item_id": comp, "value": ""}])
    assert cd.required_missing(data) == ["company"]
    data, _a, _b = cd.apply_ops(data, {}, {}, [
        {"op": "set_text", "field": "company", "item_id": comp, "value": "Новое описание компании"}])
    assert [i["text"] for i in items(data, "company")] == ["Новое описание компании"]
    assert cd.required_missing(data) == []


def test_removed_client_items_leave_questions_and_do_not_eat_limit():
    """С6 приемки: убранный ввод клиента не вариант вопроса и не занимает предел видимых элементов."""
    data = cd.build(FACTS, {}, None, {}, version=1, host="h")
    data, _a, _b = cd.apply_ops(data, {}, {}, [
        {"op": "add", "field": "services", "item_id": "nx1", "value": "Проектирование"},
        {"op": "remove", "field": "services", "item_id": "nx1"}])
    q = next(q for q in cd.questions(data, (), {}) if q["id"] == "q_services")
    assert "Проектирование" not in [o["label"] for o in q["options"]]
    for k in range(cd.MAX_ITEMS + 5):
        data, _a, _b = cd.apply_ops(data, {}, {}, [
            {"op": "add", "field": "competitors", "item_id": "n%d" % k, "value": "Фирма %d" % k},
            {"op": "remove", "field": "competitors", "item_id": "n%d" % k}])
    data, _a, _b = cd.apply_ops(data, {}, {}, [{"op": "add", "field": "competitors", "value": "Новая"}])
    assert [i["text"] for i in items(data, "competitors")] == ["Новая"]
    assert len(data["fields"]["competitors"]) <= cd.MAX_ITEMS + 1  # скрытое не копится без конца


def test_diff_does_not_offer_value_the_client_corrected():
    data = confirmed(cd.build(FACTS, {}, None, {}, version=1, host="h"))
    obs = next(i for i in items(data, "services") if i["text"] == "Обслуживание вентиляции")
    data, _a, _b = cd.apply_ops(data, {}, {}, [
        {"op": "set_text", "field": "services", "item_id": obs["id"], "value": "Сервис вентиляции"}])
    got = cd.diff(data, FACTS, {"/uslugi"})
    assert not any(c["new_text"] == "Обслуживание вентиляции" for c in got)


def test_overlay_keeps_edited_site_item():
    data = cd.build(FACTS, {}, None, {}, version=1, host="h")
    reg = data["fields"]["regions"][0]
    reg["edited"] = True  # правленое не заменяется, даже если пометка touched потерялась
    new, _changed = cd.overlay(data, [f for f in FACTS if f["value"] != reg["text"]], 2)
    assert reg["id"] in [i["id"] for i in items(new, "regions")]


def test_single_field_is_offered_as_replace():
    """С4 приемки: у описания компании найденное предлагается заменой прежнего, а не вторым описанием."""
    data = cd.build([], {"company": "Продаем вентиляторы оптом"}, None, {}, version=1, host="h")
    got = [c for c in cd.diff(data, FACTS, {"/", "/o-kompanii"}) if c["field"] == "company"]
    assert [(c["action"], c["item_id"]) for c in got] == [("replace", items(data, "company")[0]["id"])]


@pytest.mark.parametrize("field,current,action,old,new,expect", [
    ("services", "В первую очередь: Монтаж\n- Монтаж\n- Обслуживание", "add", None, "Чистка",
     "В первую очередь: Монтаж\n- Монтаж\n- Обслуживание\n- Чистка"),
    ("services", "В первую очередь: Монтаж\n- Монтаж\n- Обслуживание", "replace", "Монтаж", "Монтаж систем",
     "В первую очередь: Монтаж систем\n- Монтаж систем\n- Обслуживание"),
    ("services", "В первую очередь: Монтаж\n- Монтаж\n- Обслуживание", "remove", "Монтаж", None, "- Обслуживание"),
    ("services", "Монтаж и обслуживание", "add", None, "Чистка", "Монтаж и обслуживание\n- Чистка"),
    ("regions", "Челябинск, Вся Россия", "add", None, "Пермь", "Челябинск, Вся Россия, Пермь"),
    ("regions", "Челябинск, Пермь", "remove", "Пермь", None, "Челябинск"),
    ("company", "Продаем вентиляторы оптом", "replace", "Продаем вентиляторы оптом", "Монтаж вентиляции",
     "Монтаж вентиляции"),
    ("price_note", "Монтаж: от 7 500 руб\nЧистка: от 900 руб", "replace", "Монтаж: от 7 500 руб",
     "Монтаж: от 8 000 руб", "Монтаж: от 8 000 руб\nЧистка: от 900 руб"),
    ("sources", "https://vent.example/", "add", None, "/ceny", "https://vent.example/\nhttps://vent.example/ceny"),
    ("regions", "Тула, Москва, Московская область", "replace", "Москва, Московская область", "Пермь", "Тула, Пермь"),
    ("regions", "Москва, Московская область, Тула", "remove", "Москва, Московская область", None, "Тула"),
    ("regions", "Тула, Пермь", "remove", "тула", None, "Пермь"),
    ("audience", "Компании, Склады", "add", None, "склады", "Компании, Склады"),
])
def test_change_text_touches_only_the_changed_value(field, current, action, old, new, expect):
    assert cd.change_text(field, current, action, old, new, "https://vent.example") == expect


@pytest.mark.parametrize("field,current,action", [
    ("services", "- Монтаж", "replace"), ("regions", "Челябинск", "remove"), ("company", "Описание", "remove")])
def test_change_text_without_old_value_is_stale(field, current, action):
    with pytest.raises(cd.StaleChange):
        cd.change_text(field, current, action, "Пермь", "Тула")


def test_overlay_never_cuts_client_input_to_the_limit():
    """Н3 приемки: предел поля срезает только нетронутые элементы системы, ввод клиента фон не стирает."""
    data = cd.start({}, "h", "https://h", 0)
    for k in range(50):
        data, _a, _b = cd.apply_ops(data, {}, {}, [
            {"op": "add", "field": "competitors", "item_id": "nh%d" % k, "value": "Скрытая %d" % k},
            {"op": "remove", "field": "competitors", "item_id": "nh%d" % k}])
    for k in range(cd.MAX_ITEMS):
        data, _a, _b = cd.apply_ops(data, {}, {}, [
            {"op": "add", "field": "competitors", "item_id": "nv%d" % k, "value": "Фирма %d" % k}])
    out, _ = cd.overlay(data, [fact("competitors", "Конкурент с сайта", path="/")], 5)
    texts = [i["text"] for i in items(out, "competitors")]
    assert len(texts) == cd.MAX_ITEMS and "Конкурент с сайта" not in texts


def test_set_text_with_new_ids_keeps_the_limit():
    """Н4 приемки: новые id кабинета в set_text тоже упираются в предел видимых элементов."""
    data = cd.start({}, "h", "https://h", 0)
    ops = [{"op": "set_text", "field": "competitors", "item_id": "ns%d" % k, "value": "Фирма %d" % k}
           for k in range(cd.MAX_ITEMS + 1)]
    with pytest.raises(cd.DraftError) as e:
        cd.apply_ops(data, {}, {}, ops)
    assert (e.value.code, e.value.limit) == ("too_long", cd.MAX_ITEMS)


# Таблица состояний цели предложения (круг 4 приемки «сломай»): правка клиента не подтверждена, подтверждена,
# элемента в анкете нет, его нет в черновике. Инвариант после принятия: анкета = подтвержденные значения черновика
# (`ctext`), у цели текст = подтвержденный = принятый, старого значения и правки клиента в анкете нет, дублей нет.

def _it(iid, text, status="confirmed", origin="site", ctext="same", **kw):
    item = {"id": iid, "text": text, "status": status, "origin": origin, "sources": [], "sensitive": False,
            "edited": origin == "client", "touched": False, "priority": False, "conflict": None, "hidden": False,
            "added_version": 1, "key": cd.key_of(text), "group": kw.pop("group", None), "kind": None, "rule": None}
    if ctext is not None:
        item["ctext"] = text if ctext == "same" else ctext
    item.update(kw)
    return item


def _brief_of(data, field):
    """Текст поля из подтвержденных значений черновика (как его записало бы подтверждение)."""
    snap = copy.deepcopy(data)
    for i in snap["fields"][field]:
        i["text"] = i.get("ctext") or ""
    return cd.render(snap, {}, include=lambda i: cd.visible(i) and i.get("ctext") is not None, fields=[field])[field]


def _parts(field, text):
    sep = "," if field in cd.COMMA_FIELDS else "\n"
    return sorted(p.strip() for p in text.split(sep) if p.strip())


PRICE_OLD, PRICE_NEW = "Монтаж: от 7 500 руб", "Монтаж: от 9 500 руб"
STATES = [
    # (название, поле, элементы, анкета, предложение, ожидаемая анкета)
    ("подтверждено", "price_note", [_it("p", PRICE_OLD, group="g"), _it("q", "Чистка: от 900 руб")],
     PRICE_OLD + "\n" + "Чистка: от 900 руб", ("replace", "p", PRICE_OLD), PRICE_NEW + "\nЧистка: от 900 руб"),
    ("подтверждено, правка клиента без подтверждения", "price_note",
     [_it("p", "Монтаж: от 7 000 руб", "suggested", "client", ctext=PRICE_OLD, group="g")],
     PRICE_OLD, ("replace", "p", PRICE_OLD), PRICE_NEW),
    ("противоречие, не подтверждалось", "price_note",
     [_it("p", PRICE_OLD, "needs_input", ctext=None, conflict=[{"text": PRICE_OLD}, {"text": "x"}]),
      _it("q", "Чистка: от 900 руб")],
     "Чистка: от 900 руб", ("replace", "p", PRICE_OLD), "Чистка: от 900 руб\n" + PRICE_NEW),
    ("свой ввод без подтверждения", "price_note", [_it("p", "Монтаж: от 7 000 руб", "suggested", "client", ctext=None)],
     "", ("replace", "p", "Монтаж: от 7 000 руб"), PRICE_NEW),
    ("подтверждено, цели в черновике нет", "price_note", [], PRICE_OLD, ("replace", "gone", PRICE_OLD), PRICE_NEW),
    ("подтверждено, убрано клиентом без подтверждения", "regions",
     [_it("r", "Челябинск", hidden=True), _it("s", "Тула")], "Челябинск, Тула", ("replace", "r", "Челябинск"),
     "Пермь, Тула"),
    ("одиночное из анкеты", "company", [_it("c", "Продаем вентиляторы оптом", origin="brief")],
     "Продаем вентиляторы оптом", ("replace", "c", "Продаем вентиляторы оптом"), "Монтаж вентиляции"),
    ("одиночное, правка клиента без подтверждения", "company",
     [_it("c", "Моя правка", "suggested", "client", ctext="Старое описание")], "Старое описание",
     ("replace", "c", "Старое описание"), "Монтаж вентиляции"),
    ("одиночное, не подтверждалось", "tone", [_it("t", "Спокойно", "suggested", "system", ctext=None)], "",
     ("replace", "t", "Спокойно"), "Дружелюбно"),
    ("удаление подтвержденного", "regions", [_it("r", "Челябинск"), _it("s", "Тула")], "Челябинск, Тула",
     ("remove", "r", "Челябинск"), "Тула"),
    ("удаление, правка клиента без подтверждения", "regions",
     [_it("r", "Челябинская обл.", "suggested", "client", ctext="Челябинск"), _it("s", "Тула")], "Челябинск, Тула",
     ("remove", "r", "Челябинск"), "Тула"),
    ("удаление неподтвержденного", "regions", [_it("r", "Пермь", "found", ctext=None), _it("s", "Тула")], "Тула",
     ("remove", "r", "Пермь"), "Тула"),
    ("добавление при правке клиента рядом", "services",
     [_it("a", "Монтаж"), _it("b", "Сервис и ремонт", "suggested", "client", ctext="Обслуживание")],
     "- Монтаж\n- Обслуживание", ("add", None, None), "- Монтаж\n- Обслуживание\n- Чистка"),
    # проба 18 приемки PR 967: цену не подтверждали, а тот же текст вписали в анкету в другой вкладке
    ("найдено и тот же текст уже в анкете", "price_note", [_it("p", PRICE_OLD, "found", ctext=None)], PRICE_OLD,
     ("replace", "p", PRICE_OLD), PRICE_NEW),
]
STALE = "change_stale"
STATES += [
    # карточка построена на другом основании, чем нынешнее: 409, ничего не меняется
    ("после карточки клиент подтвердил другую цену", "price_note", [_it("p", "Монтаж: от 7 000 руб", group="g")],
     "Монтаж: от 7 000 руб", ("replace", "p", PRICE_OLD), STALE),
    ("после карточки клиент правил неподтвержденное", "tone", [_it("t", "Строго", "suggested", "client", ctext=None)],
     "", ("replace", "t", "Спокойно"), STALE),
    ("после карточки анкету изменили и выбрали черновик, значения там нет", "regions",
     [_it("r", "Челябинск", ctext=None), _it("s", "Тула", ctext=None)], "Омск", ("remove", "r", "Челябинск"), STALE),
    ("подтвержденного значения в анкете нет", "regions", [_it("r", "Челябинск")], "Тула",
     ("replace", "r", "Челябинск"), STALE),
    ("значение в несколько строк пропало из анкеты", "price_note",
     [_it("p", PRICE_OLD + "\n" + "Монтаж: от 9 000 руб", group="g")], "Чистка: от 900 руб",
     ("replace", "p", PRICE_OLD + "\n" + "Монтаж: от 9 000 руб"), STALE),
]
NEW = {"price_note": PRICE_NEW, "regions": "Пермь", "company": "Монтаж вентиляции", "tone": "Дружелюбно",
       "services": "Чистка"}


@pytest.mark.parametrize("name,field,its,brief_text,change,expect", STATES, ids=[s[0] for s in STATES])
def test_accept_state_table(name, field, its, brief_text, change, expect):
    action, item_id, old = change
    data = {"fields": {f: [] for f in cd.PROFILE_FIELDS}, "origin": "https://h"}
    data["fields"][field] = copy.deepcopy(its)
    ch = {"id": "ch1", "field": field, "action": action, "item_id": item_id, "old_text": old,
          "new_text": None if action == "remove" else NEW[field], "sources": []}
    if expect == STALE:
        with pytest.raises(cd.StaleChange):
            cd.accept(data, {field: brief_text}, [ch], version=2)
        assert data["fields"][field] == its
        return
    assert not cd.outdated(data, ch)
    out, texts = cd.accept(data, {field: brief_text}, [ch], version=2)
    assert texts[field] == expect
    assert _parts(field, _brief_of(out, field)) == _parts(field, texts[field])  # анкета = подтвержденное черновика
    target = next((i for i in out["fields"][field] if i["id"] == item_id), None)
    if action == "replace" and target is not None:
        assert (target["text"], target["status"], target["ctext"], target["hidden"]) == (
            NEW[field], "confirmed", NEW[field], False)  # подтверждение не откатит принятое
    if action == "remove" and target is not None:
        assert target["hidden"] and target["ctext"] is None
    if action == "add":
        assert [i["text"] for i in out["fields"][field] if i["text"] == NEW[field]] == [NEW[field]]
    assert data["fields"][field] == its  # вход не меняется


def test_accept_of_vanished_confirmed_value_is_stale():
    data = {"fields": {"regions": [_it("r", "Челябинск")]}}
    with pytest.raises(cd.StaleChange) as e:
        cd.accept(data, {"regions": "Тула"}, [{"id": "ch9", "field": "regions", "action": "replace", "item_id": "r",
                                              "old_text": "Челябинск", "new_text": "Пермь"}], version=2)
    assert e.value.args == ("ch9",)


def test_confirmed_text_survives_client_edit_and_rebase_to_draft_drops_it():
    data = cd.build([], {"company": "Описание из анкеты", "regions": "Тула"}, None, {}, version=1, host="h")
    comp = items(data, "company")[0]["id"]
    data, _a, base = cd.apply_ops(data, {}, {}, [{"op": "set_text", "field": "company", "item_id": comp,
                                                  "value": "Правка"}])
    assert cd.confirmed_text(items(data, "company")[0]) == "Описание из анкеты"  # правка анкету не меняла
    reg = items(data, "regions")[0]["id"]
    data, _a, _b = cd.apply_ops(data, {}, base, [{"op": "rebase", "field": "regions", "keep": "draft"}],
                                brief_data={"regions": "Пермь"})
    assert cd.confirmed_text(items(data, "regions")[0]) is None  # анкета другая: значение черновика в ней не ищется
    _out, texts = cd.accept(data, {"regions": "Пермь"}, [{"id": "x", "field": "regions", "action": "replace",
                                                         "item_id": reg, "old_text": "Тула", "new_text": "Омск"}],
                            version=2)
    assert texts["regions"] == "Пермь, Омск"


def test_change_text_replaces_value_of_several_lines():
    both = "Монтаж: от 7 500 руб\nМонтаж: от 9 000 руб"
    assert cd.change_text("price_note", both + "\nЧистка: от 900 руб", "replace", both, "Монтаж: от 9 500 руб") == (
        "Монтаж: от 9 500 руб\nЧистка: от 900 руб")


def test_keep_draft_after_other_tab_keeps_values_still_in_brief():
    """Р2 приемки: анкету поправили в другой вкладке (строку дописали), клиент выбрал «оставить черновик». Цена,
    которая в анкете осталась, остается подтвержденной; принятая затем замена меняет ее, а не дописывает вторую."""
    data = {"fields": {f: [] for f in cd.PROFILE_FIELDS}}
    data["fields"]["price_note"] = [_it("p", PRICE_OLD, group="g"), _it("q", "Чистка: от 900 руб")]
    other_tab = PRICE_OLD + "\nВыезд замерщика бесплатно"
    data, _a, base = cd.apply_ops(data, {}, {}, [{"op": "rebase", "field": "price_note", "keep": "draft"}],
                                  brief_data={"price_note": other_tab})
    by_id = {i["id"]: i for i in data["fields"]["price_note"]}
    assert (cd.confirmed_text(by_id["p"]), cd.confirmed_text(by_id["q"])) == (PRICE_OLD, None)
    ch = {"id": "c", "field": "price_note", "action": "replace", "item_id": "p", "old_text": cd.basis_of(by_id["p"]),
          "new_text": PRICE_NEW}
    _out, texts = cd.accept(data, {"price_note": other_tab}, [ch], version=2)
    assert texts["price_note"] == PRICE_NEW + "\nВыезд замерщика бесплатно"


def test_card_shows_brief_value_as_basis():
    """Карточка замены показывает и хранит значение из анкеты (основание), а не неподтвержденную правку клиента."""
    data = confirmed(cd.build(FACTS, {}, None, {}, version=1, host="h"))
    for i in data["fields"]["price_note"]:
        i["ctext"] = i["text"]
    pid = items(data, "price_note")[0]["id"]
    data, _a, _b = cd.apply_ops(data, {}, {}, [{"op": "set_text", "field": "price_note", "item_id": pid,
                                                "value": "Монтаж: от 7 000 руб за точку"}])
    got = cd.diff(data, [fact("price_note", "Монтаж: от 9 500 руб за точку", path="/ceny", sensitive=True,
                              group="монтаж")], {"/ceny"})
    rep = next(c for c in got if c["action"] == "replace")
    assert rep["old_text"] == "Монтаж: от 7 500 руб за точку"


def test_in_text_for_single_field_is_whole_value():
    assert cd.in_text("company", "Монтаж вентиляции", "монтаж вентиляции")
    assert not cd.in_text("company", "Монтаж вентиляции", "Монтаж")
    assert cd.in_text("regions", "Тула, Москва, Московская область", "Москва, Московская область")
    assert not cd.in_text("price_note", "Чистка: от 900 руб", "Монтаж: от 7 500 руб")


def test_removal_of_unconfirmed_value_leaves_brief_even_if_text_is_there():
    """Только замена подбирает тот же текст в анкете; удаление неподтвержденного анкету не меняет."""
    data = {"fields": {"regions": [_it("r", "Пермь", "found", ctext=None)]}}
    _out, texts = cd.accept(data, {"regions": "Пермь"}, [{"id": "c", "field": "regions", "action": "remove",
                                                         "item_id": "r", "old_text": "Пермь"}], version=2)
    assert texts["regions"] == "Пермь"


@pytest.mark.parametrize("old,brief_text", [
    # блок из двух строк внутри чужой строки: чужие условия к новой цене не приписываются
    ("Монтаж от 900 руб\nМонтаж от 1 500", "Монтаж от 900 руб\nМонтаж от 1 500 000 руб под ключ"),
    (PRICE_OLD, PRICE_OLD + "\n" + PRICE_NEW),  # новое уже вписано: вторым не дублируется
])
def test_unlinked_replace_never_eats_or_doubles_lines(old, brief_text):
    data = {"fields": {"price_note": [_it("p", old, "found", ctext=None)]}}
    _out, texts = cd.accept(data, {"price_note": brief_text}, [{"id": "c", "field": "price_note", "action": "replace",
                                                               "item_id": "p", "old_text": old,
                                                               "new_text": PRICE_NEW}], version=2)
    expect = brief_text if PRICE_NEW in brief_text else brief_text + "\n" + PRICE_NEW
    assert texts["price_note"] == expect


@pytest.mark.parametrize("found,fixed", [
    ("Частные лица", "private"), ("Частных клиентов", "private"), ("Физические лица", "private"),
    ("Компании (B2B)", "business"), ("Оптовые покупатели", "wholesale"), ("Госзаказчики", "government"),
])
def test_audience_from_site_replaces_the_same_ready_option(found, fixed):
    """«Частные лица» с сайта и готовое «Частных клиентов» это одно и то же: на экране и в анкете по разу."""
    data = cd.build([fact("audience", found, ["для них"], status="suggested")], {}, None, {}, version=1, host="h")
    item = items(data, "audience")[0]
    old = {cd.Q_AUDIENCE: {"options": [fixed]}}  # ответ, данный до этой правки
    q = next(q for q in cd.questions(data, [], old) if q["id"] == cd.Q_AUDIENCE)
    assert [o["id"] for o in q["options"] if o["id"] in (item["id"], fixed)] == [item["id"]]
    assert cd.render(data, old)["audience"] == found
    data, answers, _ = cd.apply_ops(data, old, {}, [{"op": "choose", "field": cd.Q_AUDIENCE, "value": item["id"]}])
    assert answers[cd.Q_AUDIENCE]["options"] == []


def test_narrower_audience_keeps_the_ready_option():
    data = cd.build([fact("audience", "Компании, строящие дома", ["для них"], status="suggested")], {}, None, {},
                    version=1, host="h")
    q = next(q for q in cd.questions(data, [], {}) if q["id"] == cd.Q_AUDIENCE)
    assert "business" in [o["id"] for o in q["options"]]


@pytest.mark.parametrize("hidden,by_client,old_choice,expected", [
    (True, True, [], [("private", False)]),  # убранное клиентом не заменяет готовый вариант
    (False, True, [], [("item", True)]),  # добавленное клиентом заменяет
    (True, False, [], [("item", False)]),  # снятое предложенное остается вариантом
    (True, False, ["private"], [("item", True)]),  # прежний ответ готовым вариантом отмечает ту же строку
])
def test_hidden_audience_and_the_same_ready_option(hidden, by_client, old_choice, expected):
    data = cd.build([fact("audience", "Частные лица", ["для них"], status="suggested")], {}, None, {},
                    version=1, host="h")
    item = items(data, "audience")[0]
    item["hidden"] = hidden
    if by_client:
        item["origin"] = cd.CLIENT
    q = next(q for q in cd.questions(data, [], {cd.Q_AUDIENCE: {"options": old_choice}}) if q["id"] == cd.Q_AUDIENCE)
    shown = [("item" if o["id"] == item["id"] else o["id"], o["preselected"])
             for o in q["options"] if o["id"] in (item["id"], "private")]
    assert shown == expected


@pytest.mark.parametrize("over", [{"origin": cd.BRIEF}, {"status": cd.NEEDS_INPUT}])
def test_hidden_audience_that_is_no_option_keeps_the_ready_one(over):
    data = cd.build([fact("audience", "Физ. лица", ["для них"], status="suggested")], {}, None, {},
                    version=1, host="h")
    items(data, "audience")[0].update(hidden=True, **over)
    q = next(q for q in cd.questions(data, [], {}) if q["id"] == cd.Q_AUDIENCE)
    assert [o["id"] for o in q["options"]][0] == "private"
