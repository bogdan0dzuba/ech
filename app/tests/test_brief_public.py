"""Облачный бриф (Issue #96): поля опыта, источников и тематики, текст и хеш, автопроверка ПДн, просмотр и выгрузка."""
import ast
import hashlib
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select

from echo_api import brief as brief_svc
from echo_api import labels, pii
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import Brief, PlatformAuditLog

H = {"Origin": ORIGIN}
CARD = "перевод на карту 4276 1234 5678 9014"  # номер вымышлен; меткой не заменяется, поле останавливает анкету
FULL = {"company": "ВентПром", "services": "Монтаж вентиляции", "regions": "Челябинск"}


def put(web, data):
    r = web.put("/api/brief", json={"data": data}, headers=H)
    assert r.status_code == 200, r.text
    return r


def pub(web):
    return web.get("/api/brief/public").json()


def admin_and_client(web, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    return web, petr, petr.get("/api/me").json()["client"]["id"]


# ---------- автопроверка ПДн ----------

@pytest.mark.parametrize("text,kind", [
    ("пишите на ivan@firma.ru", "email"),
    ("звоните +7 (912) 345-67-89", "телефон"),
    ("8 912 345 67 89", "телефон"),
    ("ИНН 7701234567", "ИНН"),
    ("СНИЛС 112-233-445 95", "СНИЛС"),
    ("паспорт 45 12 123456", "паспорт"),
    ("офис на ул. Ленина, д. 5", "адрес"),
    ("основатель Иван Петрович Сидоров", "ФИО"),
    ("директор Сидоров И. И.", "ФИО"),
    ("И.И. Сидоров руководит", "ФИО"),
    ("Меня зовут Олег", "ФИО"),
    ("Опыт: Мария Орлова открыла компанию в 2015", "ФИО"),
    ("Опыт: в 2015 году у нас работал Сергей Иванов", "ФИО"),
    ("ivan​@firma.ru", "email"),  # невидимый знак внутри
    ("＋７ ９１２ ３４５ ６７ ８９", "телефон"),  # «широкие» знаки приводятся к обычным
])
def test_pii_kinds_found(text, kind):
    assert kind in pii.kinds(text)


@pytest.mark.parametrize("text", [
    "Монтаж вентиляции для складов и цехов",
    "Работаем с 2010 года, выполнили 120 объектов",
    "Гарантия 5 лет, сроки 10-14 дней, цена от 7 500 руб за точку",
    "Сертификат ISO 9001, лицензия МЧС",
    "Роман с вентиляцией у нас давний",
])
def test_pii_ordinary_text_clean(text):
    assert pii.kinds(text) == []


# Секреты и частые форматы личных данных, которые первая версия проверки пропускала (аудит A3-02, Issue #632).
# Значения вымышленные; номер карты и ИНН построены с верной контрольной суммой.
@pytest.mark.parametrize("text,kind", [
    ("Звоните директору 79991234567 в любое время", "телефон"),
    ("Телефон +7 999 12 34 567", "телефон"),
    ("Пишите в WhatsApp wa.me/79991234567", "ссылка на аккаунт"),
    ("Минск: +375 29 123-45-67", "телефон"),
    ("восемь девятьсот девяносто девять сто двадцать три сорок пять шестьдесят семь", "телефон"),
    ("Запись по телефону 123-45-67 (Тверь)", "телефон"),
    ("Личный телеграм владельца @sergey_private_1985", "ссылка на аккаунт"),
    ("Личный канал t.me/sergey_private_1985", "ссылка на аккаунт"),
    ("Страница владельца vk.com/id123456789", "ссылка на аккаунт"),
    ("Главный врач Хабибуллин Ильдар принимает по средам", "ФИО"),
    ("Owner: Ivan Petrov", "ФИО"),
    ("Живет директор: Москва, Ленинский 15, квартира 45", "адрес"),
    ("серия 4510 номер 123456 выдан ОВД", "паспорт"),
    ("реквизиты физлица 770123456703", "ИНН"),
    ("перевод на карту 4276 1234 5678 9014", "банковская карта"),
    ("карта 4276123456789014", "банковская карта"),
    ("день рождения директора 12.03.1985", "дата рождения"),
    ("Доступ в админку сайта: логин admin пароль Qwerty!2026", "секрет"),
    ("Логин: admin", "секрет"),
    ("Ключ API sk-live-51Hxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx", "секрет"),
    ("токен бота 1234567890:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw", "секрет"),
    ("https://admin:S3cretPass@old.example.ru/wp-admin/", "секрет"),
    ("пароль приложения abcd EFGH 1234 ijkl MNOP 5678", "секрет"),
    ("token ghp_abcdefghijklmnopqrstuvwxyz0123456789", "секрет"),
    ("-----BEGIN RSA PRIVATE KEY-----", "секрет"),
    ("ключ a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8", "секрет"),
    ("почта ivan sobaka mail tochka ru", "email"),
    ("ivan(a)mail.ru", "email"),
    ("Директор Хабибуллин Ильдар", "ФИО"),
    ("директор Иван Петров ведет прием", "ФИО"),
    ("родилась 1 февраля 1985 года", "дата рождения"),
    ("pass Qwerty2024!", "секрет"),
    ("admin / Qwerty123", "секрет"),
    ("Личный канал telegram.me/sergey_1985", "ссылка на аккаунт"),
    ("Личный канал https://t.me/s/sergey_1985", "ссылка на аккаунт"),
])
def test_pii_second_wave_found(text, kind):
    assert kind in pii.kinds(text)


@pytest.mark.parametrize("text", [
    "Цена от 7 500 000 руб, сроки 14-21 день, 2026-12-16",
    "Основана 01.09.1995, офис оф. 12, ISO 9001:2015, ГОСТ Р 52501-2005",
    "Подключаем WordPress, ключ доступа выдает клиент в кабинете",
    "Логин в личный кабинет занимает 2 минуты",
    "Цены: 3500 руб за 10 000 знаков, пакет 25 000 руб в месяц, скидка 15%",
    "Каталог из 12345678901234 позиций",
    "Номер заказа 4276123456789010 (контрольная сумма не сходится)",
    "Артикул 770123456704 не ИНН",
    "Позвоните нам: номер указан на сайте компании",
    "Подробности на example.com/very-long-page-name-with-digits-2026-and-more-text",
    "восемь тысяч девятьсот рублей, пять тысяч двести рублей",
    "Директор по развитию отвечает за проект",
    "Ремонт квартиры 45 м²",
    "Ремонт квартиры 1-3 комнатные и студии",
    "Отделка квартира 2-комнатная под ключ",
    "Канал компании t.me/acmekotly и страница vk.com/acmekotly",
    "Менеджер Яндекс Директа настроит рекламу",
    "Основатель Школы Котлов рассказывает о монтаже",
    "Котел Navien с bypass DN20",
    "Встроенный bypass 3/4\" и Encompass 2024 года",
    "Компания родилась 1 февраля 2010 года",
    "Менеджер Проектов Компании отвечает за сроки",
    "Директор Магазина Строитель принимает заявки",
])
def test_pii_second_wave_ordinary_text_clean(text):
    assert pii.kinds(text) == [], pii.kinds(text)


def test_pii_company_name_fields_skip_role_names():
    assert "ФИО" not in pii.kinds("Клиника доктора Смирнова Сергея", names=False)
    assert "ФИО" not in pii.kinds("Директор Иван Петров основал клинику", names=False)
    assert "ФИО" in pii.kinds("Директор Иван Петров основал клинику")


def test_pii_hostile_input_is_fast():
    for text in ["пароль " + "а " * 80000, "7 " * 100000, "+7" + "-" * 100000, "@" + "a" * 100000,
                 "1 " * 100000 + "руб", "восемь " * 60000, "abcd " * 60000, "a" * 200000, "логин " * 40000]:
        t0 = time.process_time()
        pii.kinds(text)
        assert time.process_time() - t0 < 5, text[:20]


@pytest.mark.parametrize("unit", ["+", "пароль", "pwd:", "ключ", "логин", "admin:", "ey-", "a-"])
def test_long_text_without_spaces_is_quick(unit):
    """Время растет как длина текста: 150 тысяч знаков обычно меньше 1 с, при квадратичном поиске от 12 с."""
    start = time.process_time()
    pii.kinds((unit * 150_000)[:150_000])
    assert time.process_time() - start < 5


def test_long_row_of_spaces_in_a_field_is_quick():
    start = time.process_time()
    assert "и окна" in brief_svc.public_text({"services": "Двери\n" + " " * 25_000 + "и окна"})
    assert time.process_time() - start < 5  # обычно меньше 0,1 с, при квадратичном поиске от 15 с


@pytest.mark.parametrize("text", [
    "ключ=ab+%s", "/ab+cd+%s", "+%s", "до+%s+после", "%s+/x", "я+%s", "Салон %s.",
    "пароль: " + "a" * 150 + "1", "пароль" + "отличного" * 4 + ": Qwerty12",
    "admin:" + "a" * 150 + "1", "парольный доступ: Qwerty12",
    "x-eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NSJ9.dozjgNryP4J3jVmN", "база my-app+postgresql://user:pw@host",
])
def test_secret_glued_to_other_text_found(text):
    assert "секрет" in pii.kinds(text.replace("%s", "Zx81" * 8))


@pytest.mark.parametrize("text", ["?key=%s", "/%s", "/ab+%s/x", "я%s", "%s-", "ab-%s", "a" * 40, "1" * 40, "+" * 40])
def test_part_of_an_address_is_not_a_secret(text):
    assert "секрет" not in pii.kinds(text.replace("%s", "Zx81" * 8))


def test_pii_rules_match_article_checker():
    """Шаблоны шести первых правил те же, что в проверке статей в CI: расхождение это дыра в одной из проверок."""
    path = Path(__file__).resolve().parents[2] / "scripts/check_articles.py"
    if not path.exists():
        pytest.skip("нет каталога scripts (сборка только приложения)")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    patterns = {}  # имя переменной -> текст шаблона (модуль не импортируем: у него свои зависимости)
    for node in tree.body:
        call = node.value if isinstance(node, ast.Assign) else None
        is_compile = isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "compile"
        if is_compile and isinstance(call.args[0], ast.Constant):
            patterns[node.targets[0].id] = ast.literal_eval(call.args[0])
    mine = {name: rx.pattern for name, rx in pii.RULES[:6]}
    names = {"email": "EMAIL_RE", "телефон": "PHONE_RE", "ИНН": "INN_RE", "СНИЛС": "SNILS_RE", "паспорт": "PASSPORT_RE",
             "адрес": "ADDRESS_RE"}
    theirs = {k: patterns[v] for k, v in names.items()}
    assert mine == theirs


# ---------- текст и хеш ----------

def test_public_text_has_only_cloud_fields_and_is_deterministic():
    data = {**FULL, "contact_name": "Иван", "contact_phone": "+7 912 000 00 00", "contact_email": "a@b.ru",
            "experience": "Работаем с 2010 года", "price_note": "Монтаж от 7 500 руб", "unknown": "x"}
    text = brief_svc.public_text(data, "ventprom.ru")
    assert text == brief_svc.public_text(dict(reversed(list(data.items()))), "ventprom.ru")
    assert "Иван" not in text and "a@b.ru" not in text and "unknown" not in text and "+7 912" not in text
    assert text.startswith("# Облачный бриф\n\ndomain: ventprom.ru\n\n## Компания\n\nВентПром\n")
    assert "## Опыт компании\n\nРаботаем с 2010 года\n" in text and "## Цены\n\nМонтаж от 7 500 руб\n" in text
    assert text.endswith("\n") and not text.endswith("\n\n")


def test_setting_lines_in_client_text_are_escaped():
    facts = "Работаем быстро\ndomain: evil.ru\n  - Channels: tg\nсайт : x.ru\nНаш домен: не строка настройки"
    data = {**FULL, "facts": facts}
    text = brief_svc.public_text(data, "ventprom.ru")
    assert text.count("domain: ventprom.ru") == 1 and "\\domain: evil.ru" in text
    assert "\\  - Channels: tg" in text and "\\сайт : x.ru" in text
    assert "\nНаш домен: не строка настройки" in text  # слово в середине строки не трогаем
    import re
    setting = re.compile(r"(?im)^\s*[-*]?\s*(?:channels|каналы)\s*:")
    assert not setting.search(text)  # как читает check_articles.brief_channels


def test_sha_is_first_12_of_sha256_and_ignores_contacts():
    a = brief_svc.public_text(FULL)
    b = brief_svc.public_text({**FULL, "contact_phone": "+7 912 000 00 00"})
    assert a == b and brief_svc.public_sha(a) == hashlib.sha256(a.encode()).hexdigest()[:12]
    assert brief_svc.public_sha(brief_svc.public_text({**FULL, "experience": "Опыт 5 лет"})) != brief_svc.public_sha(a)


def test_new_fields_saved_and_limited(web, db, gw):
    sign_in(web)
    r = put(web, {"experience": "Работаем с 2010 года", "sources": "Свой сайт, ГОСТ 12.3", "topic": "вентиляция"})
    assert r.json()["data"]["sources"] == "Свой сайт, ГОСТ 12.3"
    r = web.put("/api/brief", json={"data": {"topic": "я" * 1001}}, headers=H)
    assert r.status_code == 422 and r.json() == {"error": "too_long", "field": "topic", "limit": 1000}


# ---------- клиентский просмотр ----------

def test_client_sees_public_view(web, db, gw):
    sign_in(web)
    empty = pub(web)
    assert empty["ready"] is False and empty["missing"] == ["company", "services", "regions"] and not empty["approved"]
    put(web, {**FULL, "contact_phone": "+7 912 000 00 00", "experience": "Работаем с 2010 года"})
    v = pub(web)
    assert v["ready"] and v["findings"] == [] and "+7 912" not in v["text"] and "ВентПром" in v["text"]
    assert v["sha"] == brief_svc.public_sha(v["text"]) and v["exported_at"] is None and v["approved"] is False


def test_findings_per_field_without_fragments(web, db, gw):
    sign_in(web)
    put(web, {**FULL, "experience": f"Основатель Иван Петрович Сидоров, {CARD}, почта ivan sobaka mail tochka ru"})
    v = pub(web)
    assert v["ready"] is False
    assert {(f["field"], f["kind"]) for f in v["findings"]} == {("experience", "банковская карта"),
                                                                ("experience", "email")}
    assert all(set(f) == {"field", "kind"} for f in v["findings"])


def test_people_and_contacts_leave_as_labels(web, db, gw):
    """Катя 29.12.2026: личные данные клиентов за границу не уходят, вместо них метки. Анкету это не останавливает."""
    sign_in(web)
    clean = brief_svc.public_text(FULL)
    assert brief_svc.LABELS_NOTE not in clean and "ИМЯ" not in clean  # нечего прятать: текст прежний байт в байт
    put(web, {**FULL, "company": "Салон Анна\nОснователь Иван Петрович Сидоров", "tone": "Как у Анны Беловой",
              "experience": "Мастер Ольга ведет прием, тел +7 912 345-67-89, olga@firma.ru",
              "facts": "Ольга училась в Москве, ставит котлы Бакси"})
    v = pub(web)
    assert v["ready"] and v["findings"] == [] and brief_svc.LABELS_NOTE in v["text"]
    assert pii.kinds(labels.LABEL.sub("•", v["text"]), names=False) == []
    for secret in ("Иван", "Сидоров", "Ольга", "Белов", "912", "olga"):
        assert secret not in v["text"], secret
    assert "Салон Анна\nОснователь ЛИЧНОЕ1" in v["text"]  # название компании остается
    assert "Мастер ИМЯ1 ведет прием, тел ЛИЧНОЕ2, ЛИЧНОЕ3" in v["text"]
    assert "ИМЯ1 училась в Москве, ставит котлы Бакси" in v["text"]  # та же метка, город и марка на месте
    assert v["text"] == pub(web)["text"]  # номера меток устойчивы: sha одобрения не меняется сам


def test_public_view_needs_login(web, db, gw):
    assert web.get("/api/brief/public").status_code == 401


def test_public_briefs_are_isolated(web, db, gw):
    sign_in(web)
    put(web, {**FULL, "experience": "Секрет клиента А"})
    gw.info = y.YandexUser("2002", "petr", "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    v = pub(other)
    assert "Секрет клиента А" not in v["text"] and "ВентПром" not in v["text"] and v["missing"]
    r = other.post("/api/admin/clients/x/brief-public/export", json={"sha": v["full_sha"]}, headers=H)
    assert r.status_code == 403


def test_domain_from_site(web, db, gw):
    sign_in(web)
    put(web, FULL)
    assert "domain:" not in pub(web)["text"]
    cid = web.get("/api/me").json()["client"]["id"]
    from echo_api.models import Site
    db.add(Site(client_id=cid, url="https://Ventprom.RU/catalog?x=1", engine="unknown"))
    db.commit()
    assert "domain: ventprom.ru\n" in pub(web)["text"]


# ---------- просмотр владельцем и выгрузка ----------

def exp(sha, recipient="ech-content"):
    """Тело выгрузки: получатель называется явно (решение 87)."""
    return {"sha": sha, "recipient": recipient}


def url(cid, action=""):
    return f"/api/admin/clients/{cid}/brief-public{action}"


def test_approve_then_export_flow(web, db, gw, monkeypatch):
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    put(petr, {**FULL, "experience": "Работаем с 2010 года"})
    v = admin.get(url(cid)).json()
    assert v["ready"] and v["approved"] is False and v["exported_at"] is None
    # без просмотра выгрузки нет
    assert admin.post(url(cid, "/export"), json=exp(v["full_sha"]), headers=H).json() == {"error": "not_approved"}
    a = admin.post(url(cid, "/approve"), json={"sha": v["full_sha"]}, headers=H)
    assert a.status_code == 200 and a.json()["approved"] is True and a.json()["approved_at"]
    e = admin.post(url(cid, "/export"), json=exp(v["full_sha"]), headers=H).json()
    assert e["text"] == v["text"] and e["exported_sha"] == v["sha"] and e["exported_at"]
    assert hashlib.sha256(e["text"].encode()).hexdigest() == e["full_sha"] and e["full_sha"].startswith(e["sha"])
    db.expire_all()
    row = db.get(Brief, cid)
    assert row.exported_sha == v["full_sha"] and row.approved_by is not None
    acts = db.execute(select(PlatformAuditLog.action, PlatformAuditLog.detail).where(
        PlatformAuditLog.action.like("brief.%")).order_by(PlatformAuditLog.id)).all()
    assert [a for a, _ in acts] == ["brief.approve", "brief.export"] and "Работаем" not in str(acts)


def test_edit_after_approval_invalidates(web, db, gw, monkeypatch):
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    put(petr, FULL)
    sha = admin.get(url(cid)).json()["full_sha"]
    admin.post(url(cid, "/approve"), json={"sha": sha}, headers=H)
    put(petr, {"experience": "Новый текст после просмотра"})  # клиент дописал
    v = admin.get(url(cid)).json()
    assert v["approved"] is False and v["full_sha"] != sha
    assert admin.post(url(cid, "/export"), json=exp(sha), headers=H).json() == {"error": "stale"}
    assert admin.post(url(cid, "/export"), json=exp(v["full_sha"]), headers=H).json() == {"error": "not_approved"}
    # контакт на хеш не влияет: просмотр остается в силе
    admin.post(url(cid, "/approve"), json={"sha": v["full_sha"]}, headers=H)
    put(petr, {"contact_phone": "+7 912 000 00 00"})
    assert admin.get(url(cid)).json()["approved"] is True


def test_pii_and_incomplete_block_approve_and_export(web, db, gw, monkeypatch):
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    assert admin.post(url(cid, "/approve"), json={"sha": "0" * 12}, headers=H).status_code == 404  # брифа нет
    put(petr, {"company": "ВентПром"})
    sha = admin.get(url(cid)).json()["full_sha"]
    assert admin.post(url(cid, "/approve"), json={"sha": sha}, headers=H).json() == {"error": "incomplete"}
    put(petr, {**FULL, "experience": CARD})
    sha = admin.get(url(cid)).json()["full_sha"]
    assert admin.post(url(cid, "/approve"), json={"sha": sha}, headers=H).json() == {"error": "pii_found"}
    # даже если владелец когда-то просмотрел чистую версию, новая находка выгрузку не откроет
    put(petr, {"experience": "Работаем с 2010 года"})
    good = admin.get(url(cid)).json()["full_sha"]
    admin.post(url(cid, "/approve"), json={"sha": good}, headers=H)
    row = db.get(Brief, cid)
    row.data = {**row.data, "experience": CARD}  # правка мимо API, хеш уже другой
    db.commit()
    assert admin.post(url(cid, "/export"), json=exp(good), headers=H).json() == {"error": "stale"}
    new = admin.get(url(cid)).json()
    assert admin.post(url(cid, "/export"), json=exp(new["full_sha"]), headers=H).json() == {"error": "pii_found"}
    db.expire_all()
    assert db.get(Brief, cid).exported_at is None


def test_approve_and_export_are_owner_only(web, db, gw, monkeypatch):
    from sqlalchemy import text

    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    put(petr, FULL)
    sha = admin.get(url(cid)).json()["full_sha"]
    gw.info = y.YandexUser("5005", "olga", "Ольга")
    staff = TestClient(app, follow_redirects=False)
    sign_in(staff, "code-4")
    db.execute(text("UPDATE app_user SET platform_role = 'admin' WHERE yandex_uid = '5005'"))
    db.execute(text("INSERT INTO admin_access (user_id, section, granted_at) SELECT id, 'clients', now() FROM app_user "
                    "WHERE yandex_uid = '5005'"))
    db.commit()
    assert staff.get(url(cid)).status_code == 200  # смотреть админу с разделом «Клиенты» можно
    for action in ("/approve", "/export"):
        r = staff.post(url(cid, action), json=exp(sha), headers=H)
        assert (r.status_code, r.json()) == (403, {"error": "super_admin_only"})


def test_admin_endpoints_need_admin_and_validate(web, db, gw, monkeypatch):
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    put(petr, FULL)
    for method, path, body in (("get", url(cid), None), ("post", url(cid, "/approve"), {"sha": "x"}),
                               ("post", url(cid, "/export"), {"sha": "x"})):
        r = getattr(petr, method)(path, **({"json": body, "headers": H} if body else {}))
        assert r.status_code == 403, (method, path)  # клиент чужие бриф не видит и не выгружает
    assert admin.post(url(cid, "/approve"), json={"sha": 5}, headers=H).status_code == 422
    assert admin.get(url("not-a-uuid")).status_code == 404


# ---------- приемка PR 311, «сломай» ----------

def test_approval_needs_full_hash_not_prefix(web, db, gw, monkeypatch):
    """О1: 12 знаков подбираются за секунды, допуск только по полному sha256."""
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    put(petr, FULL)
    v = admin.get(url(cid)).json()
    assert len(v["full_sha"]) == 64 and v["full_sha"].startswith(v["sha"])
    for short in (v["sha"], v["full_sha"].upper(), v["full_sha"][:63]):
        assert admin.post(url(cid, "/approve"), json={"sha": short}, headers=H).json() == {"error": "stale"}
    assert admin.post(url(cid, "/approve"), json={"sha": v["full_sha"]}, headers=H).status_code == 200
    db.expire_all()
    assert db.get(Brief, cid).approved_sha == v["full_sha"]


def test_invisible_characters_do_not_reach_stored_text(web, db, gw):
    sign_in(web)
    r = put(web, {"facts": "a\u200b\u200cb\ufeffc\u00ad"})
    assert r.json()["data"]["facts"] == "abc"


def test_approve_and_export_work_in_old_session(web, db, gw, monkeypatch):
    from sqlalchemy import text

    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    put(petr, FULL)
    v = admin.get(url(cid)).json()
    db.execute(text("UPDATE user_session SET created_at = now() - make_interval(mins => 30)"))
    db.commit()
    approved = admin.post(url(cid, "/approve"), json={"sha": v["full_sha"]}, headers=H)
    assert approved.status_code == 200 and approved.json()["approved"] is True
    db.expire_all()
    assert db.get(Brief, cid).approved_sha == v["full_sha"]
    r = admin.post(url(cid, "/export"), json=exp(v["full_sha"]), headers=H)
    assert r.status_code == 200


def test_older_session_without_super_admin_cannot_approve(web, db, gw, monkeypatch):
    from sqlalchemy import text

    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    put(petr, FULL)
    sha = admin.get(url(cid)).json()["full_sha"]
    db.execute(text("UPDATE user_session SET created_at = now() - make_interval(mins => 30)"))
    db.commit()
    r = petr.post(url(cid, "/approve"), json={"sha": sha}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "admin_only"})
    db.expire_all()
    assert db.get(Brief, cid).approved_sha is None


SETTING_BYPASSES = [
    "x\rchannels: vk", "x\u0085channels: vk", "x\u2028channels: vk", "x\n\u00a0channels: vk", "x\n\u2003channels: vk",
    "x\n- каналы : vk", "x\nCHANNELS: vk", "x\n\u200bchannels: vk", "x\nchannels\uff1a vk",
]


@pytest.mark.parametrize("facts", SETTING_BYPASSES)
def test_setting_lines_cannot_be_smuggled(facts):
    """О2: после нормализации ни одна строка текста клиента не читается как настройка проверкой статей."""
    import re

    data = {**FULL, "facts": facts, "goal": "x\n  сайт: competitor.ru"}
    for text in (brief_svc.public_text(data), brief_svc.public_text(data, "ventprom.ru")):
        assert not re.search(r"(?im)^\s*[-*]?\s*(?:channels|каналы)\s*:", text), repr(text)
        assert not re.search(r"(?im)^\s*[-*]?\s*(?:domain|домен|сайт)\s*:\s*(?:https?://)?competitor", text), repr(text)


def test_check_articles_reads_no_settings_from_client_text(tmp_path):
    """Тот же вывод через настоящие функции проверки статей на записанных байтах (если ее зависимости есть)."""
    import importlib.util
    import sys

    pytest.importorskip("snowballstemmer")
    path = Path(__file__).resolve().parents[2] / "scripts/check_articles.py"
    if not path.exists():
        pytest.skip("нет каталога scripts")
    spec = importlib.util.spec_from_file_location("check_articles_for_brief", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    data = {**FULL, "facts": "x\rchannels: vk\n\u00a0сайт: competitor.ru", "goal": "y\u2028channels: tg"}
    f = tmp_path / "brief-public.md"
    f.write_bytes(brief_svc.public_text(data).encode("utf-8"))
    brief = f.read_text(encoding="utf-8")
    assert mod.brief_channels(brief) == {"site"} and mod.brief_domain(brief) is None


@pytest.mark.parametrize("text", [
    "Пeтр Сидoров",  # латинские e и o внутри русских слов
    "ИВАН ПЕТРОВ", "Звоните 912.345.67.89", "тел. +7.912.345.67.89", "пишите ivan(at)firma.ru",
    "ivan собака firma точка ru",
    "ИНН 77 01 23 45 67", "ИП Иванов Иван",
])
def test_pii_bypasses_found(text):
    assert pii.kinds(text, names=False if text.startswith("ИП") else True)


def test_business_names_with_given_names_are_not_pii_in_name_fields(web, db, gw):
    """Ж1: «Салон Анна», «Город Владимир» в названии, городе и конкурентах не блокируют выгрузку."""
    sign_in(web)
    put(web, {"company": "Салон Анна", "services": "Стрижки", "regions": "Город Владимир, Город Ярославль",
              "competitors": "Студия Виктория, Кафе Максим"})
    assert pub(web)["findings"] == [] and pub(web)["ready"]
    assert "ИМЯ" not in pub(web)["text"] and "ЛИЧНОЕ" not in pub(web)["text"]
    put(web, {"services": "Работает мастер Иван Петров"})  # в остальных полях имя прячется
    assert "Работает мастер ЛИЧНОЕ1" in pub(web)["text"]
    put(web, {"services": "Стрижки", "company": "ИП Иванов Иван"})  # предприниматель это ПДн даже в названии
    assert "Иванов" not in pub(web)["text"] and "ЛИЧНОЕ1" in pub(web)["text"]


def test_long_company_description_is_checked_for_names(web, db, gw):
    """Описание компании в несколько абзацев это не название: имя в нем находится (приемка PR 796)."""
    sign_in(web)
    put(web, {"company": "Монтаж вентиляции.\n\nДиректор компании Анна Смирнова лично выезжает на объекты.",
              "services": "Монтаж", "regions": "Казань"})
    assert "Директор компании ЛИЧНОЕ1 лично" in pub(web)["text"]
    put(web, {"company": "Директор Анна Смирнова лично выезжает на объекты " + "и " * 60})  # длинная одна строка
    assert "Директор ЛИЧНОЕ1 лично" in pub(web)["text"]


def test_company_name_line_stays_name_free_with_description_below(web, db, gw):
    """Название в первой строке, описание ниже: «Салон Анна» не находка; граница первой строки 100 и 101 знак."""
    sign_in(web)
    put(web, {"company": "Салон Анна\nСтрижки и окрашивание.\nРаботаем с 2010 года", "services": "Стрижки",
              "regions": "Казань"})
    assert "Салон Анна\n" in pub(web)["text"]
    put(web, {"company": "Салон Анна " + "я" * 89})  # первая строка ровно 100 знаков: название
    assert "Салон Анна " in pub(web)["text"]
    put(web, {"company": "Салон Анна " + "я" * 90})  # 101 знак одной строкой: описание, имя прячется
    assert "Анна" not in pub(web)["text"]
    put(web, {"company": "Салон Анна\nДиректор Анна Смирнова выезжает"})  # имя человека ниже первой строки
    assert "Салон Анна\nДиректор ЛИЧНОЕ1 выезжает" in pub(web)["text"]


# ---------- повторная приемка PR 311 ----------

def test_strip_invisible_covers_whole_unicode():
    """Б1: невидимое удаляется по категориям, а не по короткому списку: перебираем все кодовые точки."""
    import unicodedata

    everything = "".join(chr(c) for c in range(0x110000) if not 0xD800 <= c <= 0xDFFF)
    left = pii.strip_invisible(everything)
    bad = [hex(ord(ch)) for ch in left if unicodedata.category(ch)[0] == "C" and ch not in "\n\t"]
    assert bad == []
    for cp in (0xFE00, 0xFE0F, 0xE0100, 0xE01EF, 0x34F, 0x115F, 0x1160, 0x3164, 0xFFA0, 0xE0041, 0x202E, 0x2062, 0x80,
               0x9F):
        assert chr(cp) not in left, hex(cp)
    assert "\n" in left and "\t" in left and "Ж" in left and "\u00a0" in left  # видимое и пробелы остаются


def test_invisible_payload_cannot_be_hidden(web, db, gw):
    sign_in(web)
    hidden = "".join(chr(0xE0000 + ord(c)) for c in "Ivan Petrov +79123456789")
    r = put(web, {**FULL, "facts": "Гарантия 5 лет." + hidden + "\ufe0f\U000e0100"})
    assert r.json()["data"]["facts"] == "Гарантия 5 лет."
    v = pub(web)
    assert "\U000e0041" not in v["text"] and "Гарантия 5 лет.\n" in v["text"]
    # старая строка в базе (до правки кода) тоже не показывается невидимой
    cid = web.get("/api/me").json()["client"]["id"]
    row = db.get(Brief, cid)
    row.data = {**row.data, "facts": "Гарантия" + hidden}
    db.commit()
    assert "\U000e0041" not in pub(web)["text"]


def test_hidden_marks_do_not_split_names():
    for mark in ("\u2061", "\u034f", "\u115f", "\x80", "\u202e", "\U000e0001", "\ufe0f", "\u0301"):
        assert "ФИО" in pii.kinds(f"Иван{mark} Петров"), repr(mark)


def test_pii_search_is_linear_on_long_words():
    """Б2: бриф в 40 000 знаков не должен занимать процесс API (поиск почты был квадратичным)."""
    nasty = ["a" * 5000, "a" * 4999 + "@", "@" * 5000, ("a" * 40 + " at ") * 125, "Иван" * 1250, "ул. " * 1250,
             "1 " * 2500, "(at)" * 1250, ("x" * 60 + ".") * 80]
    start = time.perf_counter()
    for text in nasty * 4:  # 8 полей по 5000 знаков в разных видах
        pii.kinds(text)
    assert time.perf_counter() - start < 1.5
    for found in ("ivan@firma.ru", "ivan (at) mail.ru", "ivan собака mail точка ru"):
        assert pii.has_email(found), found
    assert not pii.has_email("@" * 30)  # предела на число «@» нет: одни «@» без адреса не находка


@pytest.mark.parametrize("text", [
    "Каждая собака уникальна. Подбираем стрижку", "Если собака заболела. Ветклиника работает",
    "Meet us at home. Приходите",
    "Мы at your service", "ЭкоLife", "ТехноPro", "Внедрение СRM", "Wi-Fi и ГОСТ",
])
def test_ordinary_words_are_not_pii(text):
    """Б3: слова «собака», «at» и бренды из двух алфавитов не блокируют выгрузку."""
    assert pii.kinds(text) == []


def test_client_text_is_not_rewritten_by_nfkc():
    """Б4: ИИ-автор получает текст клиента как есть («м²», «№», «½», «…»), NFKC только в копии для поиска."""
    text = brief_svc.public_text({**FULL, "facts": "от 500 ₽/м², Склад № 5, ½ ставки, Итак…"})
    assert "от 500 ₽/м², Склад № 5, ½ ставки, Итак…" in text
    assert "ФИО" in pii.kinds("Иван Петров") and "email" in pii.kinds("ＩＶＡＮ＠ｆｉｒｍａ．ｒｕ")


def test_competitors_field_skips_name_dictionary():
    findings = brief_svc.cloud_findings({"competitors": "Иван Петров, частный мастер"})
    assert findings == []  # осознанно: названия и частные мастера в списке конкурентов под просмотром владельца


# ---------- третья приемка PR 311 (4680bb2) ----------

@pytest.mark.parametrize("text", [
    "Директор Aнна Петрова", "Директор Ольгa Петрова", "Мастер Eлена Смирнова", "Пeтр Сидоров",  # латиница
    "Петрοв Иван", "Οльга Петрова",  # греческие омикроны рядом с русскими буквами
])
def test_lookalike_letters_at_word_edges_found(text):
    assert "смешение букв" in pii.kinds(text)


@pytest.mark.parametrize("text", ["ЭкоLife", "ТехноPro", "Внедрение СRM", "Wi-Fi и iPhone-ремонт", "Мастер a b"])
def test_brands_with_latin_part_not_found(text):
    assert pii.kinds(text) == []


def test_many_separators_are_not_email():
    """Р3: описание груминга с «собака» 40 раз, английский текст с «at» и ники «@salon» не блокируют выгрузку."""
    many = ("Каждая собака уникальна. " * 40, "Meet us at home. " * 40, " @salon" * 40, "собака " * 800 + "at " * 800)
    for text in many:
        assert pii.kinds(text) == [], text[:30]
    assert pii.has_email("x@y.ru " + "собака " * 100)  # настоящий адрес находится и среди разделителей


@pytest.mark.parametrize("text", [
    "ivan@mail。ru", "ivan\u2009@mail.ru", "ivan [at] mail [dot] ru", "ivan at mail dot ru", "ivan (at) mail (dot) ru",
])
def test_obfuscated_email_found(text):
    assert pii.kinds(text) == ["email"]


def test_mongolian_variation_selector_removed():
    assert pii.strip_invisible("a\u180fb") == "ab"


# ---------- дельта-приемка PR 311 (e74fe07) ----------

@pytest.mark.parametrize("text", [
    "Директор Ceргей Смирнов", "Мастер Mapия Смирнова", "Мастер MAРИЯ Смирнова",  # два и больше двойника подряд
    "Ниᴋолай", "Аʜна", "Арᴛем",  # малые прописные латинские
    "Ꭺнна", "Ⲟльга", "Օльга", "Οльга",  # чероки, коптский, армянский, греческий
    "Aнна", "Ольгa", "Пeтр",
])
def test_lookalike_runs_found(text):
    assert "смешение букв" in pii.kinds(text)


@pytest.mark.parametrize("text", [
    "ЭкоLife", "ТехноPro", "СRM", "SEOшник", "CRMке", "PHPшник", "Hotelье", "ТехноX",  # бренды и жаргон
    "резистор 10 кΩ", "толщина 5 µм",  # знаки Ома и микро (после NFKC они греческие)
])
def test_brands_and_units_not_mixed_alphabet(text):
    assert "смешение букв" not in pii.kinds(text)


@pytest.mark.parametrize("text", ["ivan@mail dot ru", "ivan@mail[dot]ru", "ivan@mail。ru", "ivan @ mail.ru"])
def test_email_with_at_sign_and_word_dots(text):
    assert pii.kinds(text) == ["email"]


# ---------- дельта-приемка PR 311 (697ffe9) ----------

@pytest.mark.parametrize(
    "text", ["м²", "цена за м² и м³", "100 км²", "½года", "Ⅳквартал", "Київ", "Україна", "Қазақстан"]
)
def test_symbols_and_national_letters_not_mixed_alphabet(text):
    """М1 и Ж2: знаки степени, дроби, римские цифры и буквы национальных алфавитов не двойники."""
    assert pii.kinds(text) == []


@pytest.mark.parametrize("text", ["Мастер A\u0310нна Смирнова", "Áнна", "Ạнна", "Ce\u0331ргей"])
def test_accents_do_not_split_word(text):
    """М2: ударение и другие Mn после двойника не прячут слово."""
    assert "смешение букв" in pii.kinds(text)


@pytest.mark.parametrize("text", [
    "Мастер MAрия Смирнова", "Директор CEргей Смирнов", "Мастер EKатерина Смирнова", "Мастер OKсана Смирнова",
    "Мастер ОльгA Смирнова", "TAтьяна Смирнова",
])
def test_names_behind_exceptions_found_by_skeleton(text):
    """Ж1: исключения для «PHPшник» и «ТехноX» не пропускают имя, набранное двойниками."""
    assert "ФИО" in pii.kinds(text)


def test_brand_next_to_surname_is_not_a_name():
    assert pii.kinds("PHPшник Смирнов") == []


# ---------- последняя дельта PR 311 (5ab68be) ----------

@pytest.mark.parametrize("text", [
    "Мастер Қсения Смирнова", "Мастер Єлена Смирнова", "Мастер Иғорь Смирнов", "Мастер Ниқита Смирнов",
    "Мастер Оқсана Смирнова", "Мастер Үльяна Смирнова",
])
def test_national_lookalike_letters_do_not_hide_name(text):
    """П1: национальные буквы не двойники в слове, но в скелете имени заменяются русскими."""
    assert "ФИО" in pii.kinds(text)


@pytest.mark.parametrize("text", ["Мастер AHHA Смирнова", "Мастер OKCAHA Смирнова", "Мастер APTEM Смирнов"])
def test_whole_word_of_lookalikes_next_to_surname(text):
    """П2: слово целиком из прописных латинских двойников."""
    assert "ФИО" in pii.kinds(text)


@pytest.mark.parametrize("text", ["ИП ИВАНОВ ИВАН", "ИП MAкаров Иван", "ИП CEргеев Петр"])
def test_sole_trader_found_in_name_free_field(text):
    """П3: «ИП Фамилия Имя» ищется и по прописным, и по скелету, в том числе в поле компании."""
    assert "ФИО" in pii.kinds(text, names=False)


@pytest.mark.parametrize("text", ["Филиал Київ", "Ақтөбе", "Магазин EXPO", "Магазин Hope Смирнов", "Coca Cola"])
def test_final_delta_no_new_false_findings(text):
    assert pii.kinds(text) == []


# ---------- финальная правка по приемке 372d485 ----------

@pytest.mark.parametrize("text", ["Мастер Bepa Смирнова", "Мастер AHHa Смирнова", "Мастер OKCAHa Смирнова"])
def test_lookalike_word_with_mixed_case_next_to_surname(text):
    """Ф1: слово из ASCII-двойников с заглавной первой буквой, остальные любого регистра."""
    assert "ФИО" in pii.kinds(text)


@pytest.mark.parametrize("text", [
    "Индивидуальный предприниматель Иванов Иван", "ИНДИВИДУАЛЬНЫЙ ПРЕДПРИНИМАТЕЛЬ ИВАНОВ ИВАН",
    "индивидуальный предприниматель Иванов Иван",
])
def test_full_sole_trader_form_in_any_case(text):
    """Ф2: полная форма «индивидуальный предприниматель» с заглавной и прописными, в поле компании тоже."""
    assert "ФИО" in pii.kinds(text, names=False)
