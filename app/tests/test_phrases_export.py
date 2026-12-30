"""Общие фразы внешних клиентов в канале входа (#1773): кому, что, когда обновляются и забираются."""
# ruff: noqa: F811
import subprocess
from datetime import timedelta

import pytest
from sqlalchemy import select, update
from test_content_input import counts_of, full, item_of, manifest_of, run, sha  # noqa: F401  full это фикстура
from test_queries_export import COMMON, OWN, SHOP, block, lose, outside, own, put  # noqa: F401  фикстуры
from test_strategy_generation_input import load_script

from echo_api import access, content_input
from echo_api import brief as brief_mod
from echo_api import phrases_export as pe
from echo_api import queries_export as qe
from echo_api.models import Brief, Client, Connection, DeletionRequest, PlatformAuditLog, Site, now
from echo_api.webmaster_queries import generation, record_error

TEXT = pe.HEAD + "".join(p + "\n" for p in COMMON)


def given(db, manifest=None):
    return (item_of(run(db, manifest)) or {"files": {}})["files"].get(pe.NAME)


def journal(db):
    db.expire_all()
    return list(db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == pe.ACTION)
                           .order_by(PlatformAuditLog.id)))


def age(db, delta):
    db.execute(update(PlatformAuditLog).where(PlatformAuditLog.action == pe.ACTION).values(created_at=now() - delta))
    db.commit()


def rows(*queries):
    return [{"query": q, "shows": 50, "clicks": 1, "position": 23.4} for q in queries]


def holding(have):
    """Манифест, где вместо фраз уже лежит пустой файл."""
    return have.replace(sha(TEXT), pe.EMPTY)


def test_file_has_only_phrases(outside, db):
    out = run(db)
    files = item_of(out)["files"]
    assert files[pe.NAME] == TEXT and qe.NAME not in files
    assert counts_of(out)["file_topic_phrases"] == 1
    [row] = journal(db)
    assert (row.detail["sha"], row.detail["rows"], row.detail["host"]) == (sha(TEXT), 3, SHOP)
    assert "откос" not in str(row.detail)
    assert item_of(run(db, manifest_of(item_of(out)))) is None and len(journal(db)) == 1


def test_nothing_of_the_client_leaves_in_any_file(outside, db):
    """Все, что уходит в ech-content, а не только новый файл: чисел, фраз с данными и пометки об источнике нет."""
    files = item_of(run(db))["files"]
    everything = "\n".join(files.values()).lower()
    for secret in ("иван петров", "89171234567", "откосы казань", "kedr", "5000", "23.4"):
        assert secret not in everything
    for word in ("яндекс", "вебмастер", "запрос", "показ", "сайт", "20"):
        assert word not in files[pe.NAME]


def test_whole_way_to_the_repository_and_back(outside, db, tmp_path, monkeypatch):
    """Ответ сервера кладет в репозиторий скрипт раннера, он же строит следующий манифест."""
    cia = load_script("content_input_apply")
    git = ["git", "-C", str(tmp_path)]
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run([*git, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "0"],
                   check=True)
    path = tmp_path / "content" / "shop-ru" / pe.NAME
    cia.apply(tmp_path, run(db))
    assert path.read_text(encoding="utf-8") == TEXT
    assert run(db, cia.build_manifest(tmp_path))["items"] == []
    monkeypatch.setenv("ECHO_WM_QUERIES_EXPORT", "off")
    cia.apply(tmp_path, run(db, cia.build_manifest(tmp_path)))
    assert path.read_text(encoding="utf-8") == pe.WITHDRAWN
    assert run(db, cia.build_manifest(tmp_path))["items"] == []


@pytest.mark.parametrize("query", ["откосы\x00цена", "откосы\nцена", "# withdrawn=1", "откосы\tцена", "я" * 100_000,
                                   "<b>откосы</b>", "откосы \U0001f600", "", "../../откосы"])
def test_odd_query_neither_leaves_nor_stops(outside, db, monkeypatch, query):
    real = qe.wq.fresh

    def odd(session, client_id):
        row, why = real(session, client_id)
        session.expunge(row)
        row.rows = [*row.rows, *rows(query)]
        return row, why

    monkeypatch.setattr(qe.wq, "fresh", odd)
    out = run(db)
    assert item_of(out)["files"][pe.NAME] == TEXT and "phrases_error" not in out["counts"]


def test_our_sites_go_through_the_mask_too(outside, db):
    """Решение 1853: Лида и Echo AI наравне с клиентами, без чисел."""
    put(db, outside, host=OWN, rows=rows(*COMMON, "откосы лида", "кедр откосы"))
    files = item_of(run(db))["files"]
    assert files[pe.NAME] == TEXT and qe.NAME not in files


@pytest.mark.parametrize("leak", ["откосы kedr-okna.ru", "https://kedr.ru/x", "откосы точка ру", "откосы 24", "@otkosy",
                                  "кедр откосы", "откосы сосновый бор", "sosnoviy bor", "откосы иван петров"])
def test_second_layer_stops_what_the_first_one_missed(outside, db, monkeypatch, leak):
    """Первый слой сломан и пропускает все подряд: второй все равно не выпускает."""
    db.add(Client(name="ООО «Сосновый бор»", slug="sosnovyi-bor"))
    db.commit()
    monkeypatch.setattr(qe, "masked", lambda *_: [*COMMON, leak])
    assert given(db) == TEXT


def test_second_layer_knows_every_client(outside, db):
    """Чужие названия: из домена, из объекта Вебмастера, из имени и slug; обычное слово и имя службы не название."""
    shapes = (("Магазин", "c-1a2b3c4d", "https://blog.uyutdom.example/x", None),
              ("ИП Мир дверей", "magazin", None, "https:www.teplyi-pol.example:443"),
              ("Вкус сыра", "c-3c4d5e6f", None, None),
              ("Мебель Ольха", "c-4c4d5e6f", None, None),
              ("Дом для души", "c-5c4d5e6f", None, None),
              ("О сырах", "c-8c4d5e6f", None, None), ("API Окно", "c-9c4d5e6f", None, None),
              ("Теплые стены новой дачи", "c-6c4d5e6f", None, None),
              ("Большие теплые окна старого города", "c-7c4d5e6f", None, None),
              ("Компания", "c-2b3c4d5e", "https://%s.xn--p1ai" % "теплица".encode("idna").decode(), None))
    for name, slug, url, host in shapes:
        other = Client(name=name, slug=slug)
        db.add(other)
        db.flush()
        if url or host:
            db.add(Site(client_id=other.id, url=url or "https://x.example", webmaster_host_id=host))
    db.commit()
    known = pe.phrases_gate.names(db)
    for bad in ("уют дома", "уют дом цена", "мир дверей", "теплый пол цена", "магазин кедр", "установка окон ру",
                "теплицы цена", "замер точка", "замер собака", "дверей мир цена", "восемь девятьсот двенадцать",
                "вкус сыра", "вкус сыров", "вкусом сыра", "сыры вкус", "мебели ольха цена", "api окон",
                "двери в мир", "двери перед миром", "мир для двери", "дом души", "душа и дом",
                "дачи новой стены теплые", "новая дача теплая стена", "большие теплые окна старого города",
                "восемь ноль ноль", "ноль восемь", "замер сто тысяч", "первый второй", "пятый восемь",
                " ".join(["высококвалифицированный"] * 5),
                "замер окон в доме под ключ срочно", "http цена", "Замер", "замер  окон"):
        assert not pe.phrases_gate.clean(bad, known), bad
    for good in ("магазин дверей", "замер окон", "пол теплый", "блог магазина", "seo для магазина", "цена дверей",
                 "компания магазин цена", "две двери", "замер за один день",
                 "сыр цена", "мир красивых дверей", "дом цена", "первый замер", "ноль процентов",
                 "города старого окна теплые большие"):  # больше четырех слов: только в своем порядке
        assert pe.phrases_gate.clean(good, known), good


def test_second_layer_leaves_too_few_phrases(outside, db, monkeypatch):
    monkeypatch.setattr(qe, "masked", lambda *_: [*COMMON[:2], "kedr.ru"])
    assert given(db) is None and journal(db)[-1].detail["rows"] == 0


def test_second_layer_failure_gives_nothing(outside, db, monkeypatch):
    monkeypatch.setattr(pe.phrases_gate, "names", lambda *_: 1 / 0)
    out = run(db)
    assert pe.NAME not in item_of(out)["files"] and out["counts"]["phrases_error"] == 1


def test_too_long_brief_costs_only_the_phrases(outside, db, monkeypatch):
    monkeypatch.setattr(pe.qe.query_mask, "SECONDS", -1)
    out = run(db)
    assert {"brief-public.md", "site-pages.tsv"} <= set(item_of(out)["files"]) and pe.NAME not in item_of(out)["files"]
    assert out["counts"]["phrases_error"] == 1


def test_pause_and_refresh(outside, db):
    have = manifest_of(item_of(run(db)))
    put(db, outside, host=SHOP, rows=rows(*COMMON, "замер"))
    assert item_of(run(db, have)) is None  # файлу меньше недели
    age(db, qe.REFRESH + timedelta(minutes=1))
    assert given(db, have) == pe.HEAD + "вакуумный замер\nзамер\nоткосы цена\nтонировка стекла\n"


def test_same_list_is_confirmed_weekly(outside, db):
    have = manifest_of(item_of(run(db)))
    age(db, qe.REFRESH + timedelta(minutes=1))
    assert item_of(run(db, have)) is None and len(journal(db)) == 2
    assert item_of(run(db, have)) is None and len(journal(db)) == 2


def test_lost_push_is_repeated_without_second_journal_row(outside, db):
    have = manifest_of(item_of(run(db)), skip=(pe.NAME,))
    assert given(db, have) == TEXT and len(journal(db)) == 1


@pytest.mark.parametrize("how", ["name", "slug", "domain", "brief", "code"])
def test_new_name_or_rules_do_not_wait_a_week(outside, db, monkeypatch, how):
    """Прежняя фраза могла стать названием клиента."""
    have = manifest_of(item_of(run(db)))
    brief = db.get(Brief, outside)
    if how == "name":
        db.get(Client, outside).name = "Откосы"
    elif how == "slug":
        db.get(Client, outside).slug = "otkosy"
        have = have.replace("shop-ru\t", "otkosy\t")
    elif how == "domain":
        db.scalar(select(Site).where(Site.client_id == outside)).url = "https://otkosy.example"
    elif how == "code":
        monkeypatch.setattr(pe, "CODE", "x")
        monkeypatch.setattr(qe.query_mask, "MIN_SHOWS", 5001)
    else:
        brief.data = {**brief.data, "services": "откосы, тонировка стекла, вакуумный замер, кедр, монтаж",
                      "contact_name": "Откос"}
    db.flush()
    brief.approved_sha = brief_mod.public_state(db, outside, brief)["full_sha"]
    db.commit()
    out = run(db, have)
    assert [i["files"][pe.NAME] for i in out["items"]] == [pe.WITHDRAWN]


@pytest.mark.parametrize("how", ["revoked", "needs_action", "switch", "old_ctl", "site", "other_own_site", "forbidden",
                                 "erased"])
def test_lost_permission_empties_the_file_once(outside, db, monkeypatch, how):
    have = manifest_of(item_of(run(db)))
    if how == "site":
        db.scalar(select(Site).where(Site.client_id == outside)).webmaster_host_id = "https:drugoi.ru:443"
        db.commit()
    else:
        lose(db, outside, monkeypatch, how)
    assert given(db, have) == pe.WITHDRAWN
    assert journal(db)[-1].detail["rows"] == 0
    assert item_of(run(db, holding(have))) is None and given(db) is None
    monkeypatch.setenv("ECHO_WM_QUERIES_EXPORT", "on")
    put(db, outside, host=SHOP, rows=rows(*COMMON))
    assert given(db, holding(have)) == TEXT  # доступ вернулся: ждать неделю не нужно


def other_files(out):
    """Файлы клиента без пометки остановки (#1856): она не про фразы."""
    item = item_of(out)
    return {k: v for k, v in item["files"].items() if k != content_input.IMPROVE} if item else {}


@pytest.mark.parametrize("how", ["switch", "forbidden", "not_found", "token_rejected", "erased", "deletion"])
@pytest.mark.parametrize("why", ["brief", "hold", "pages"])
def test_withdrawal_reaches_a_client_the_channel_skips(outside, db, monkeypatch, why, how):
    have = manifest_of(item_of(run(db)))
    block(db, outside, why)
    assert other_files(run(db, have)) == {}  # разрешение в силе: файл остается, нового не уходит
    if how == "switch":
        monkeypatch.setenv("ECHO_WM_QUERIES_EXPORT", "off")
    elif how == "erased":
        lose(db, outside, monkeypatch, how)
    elif how == "deletion":
        db.add(DeletionRequest(client_id=outside, client_ref=str(outside), status="new"))
        db.commit()
    else:
        assert record_error(db, outside, SHOP, how, now(), issued=generation(db, outside))
        db.commit()
    assert other_files(run(db, have)) == {pe.NAME: pe.WITHDRAWN}


@pytest.mark.parametrize("how", ["revoked", "erased"])
def test_lost_withdrawal_is_repeated(outside, db, monkeypatch, how):
    """Пустой файл не доехал до репозитория: следующий запуск забирает фразы снова."""
    have = manifest_of(item_of(run(db)))
    lose(db, outside, monkeypatch, how)
    assert [given(db, have) for _ in range(2)] == [pe.WITHDRAWN] * 2


def test_file_without_our_record_or_brief_is_taken_back(outside, db):
    line = "shop-ru\t%s\t%s\n" % (pe.NAME, "a" * 64)
    block(db, outside, "hold")
    assert given(db, line) == pe.WITHDRAWN
    db.delete(db.get(Brief, outside))
    db.commit()
    assert given(db, line) == pe.WITHDRAWN


def rename(db, cid, name):
    db.get(Client, cid).name = name
    db.flush()
    brief = db.get(Brief, cid)
    brief.approved_sha = brief_mod.public_state(db, cid, brief)["full_sha"]
    db.commit()


@pytest.mark.parametrize("then", ["hold", "brief", "pages", "stale"])
def test_lost_replacement_is_not_forgotten(outside, db, then):
    """Клиента переименовали, новый список не доехал, а потом собрать его стало нельзя: прежний все равно забирается."""
    put(db, outside, host=SHOP, rows=rows(*COMMON, "замер"))
    have = manifest_of(item_of(run(db)))
    rename(db, outside, "Откосы")
    assert "откосы" not in given(db, have)
    if then == "stale":
        put(db, outside, host=SHOP, fetched=now() - timedelta(days=8))
    else:
        block(db, outside, then)
    assert [given(db, have) for _ in range(2)] == [pe.WITHDRAWN] * 2


def test_broken_mask_still_takes_back(outside, db, monkeypatch):
    have = manifest_of(item_of(run(db)))
    monkeypatch.setattr(qe, "masked", lambda *_: 1 / 0)
    monkeypatch.setattr(qe, "REFRESH", timedelta(0))
    out = run(db, have)
    assert out["counts"]["phrases_error"] == 1 and item_of(out) is None  # имя и правила прежние
    rename(db, outside, "Откосы")
    assert given(db, have) == pe.WITHDRAWN


def test_phrases_in_a_folder_taken_by_a_new_client_are_emptied(outside, db):
    """Папка осталась от удаленного клиента, а ее имя занял новый: свои файлы он туда не кладет (решение 1900), но и
    чужие фразы там не остаются."""
    out = run(db, "shop-ru\t%s\t%s\n" % (pe.NAME, "a" * 64))
    assert out["counts"]["folder_taken"] == 1
    assert item_of(out)["files"] == {pe.NAME: pe.WITHDRAWN}


def test_folder_without_a_client_is_emptied(outside, db):
    line = "ushel\t%s\t%s\n"
    out = run(db, line % (pe.NAME, "a" * 64))
    assert item_of(out, "ushel")["files"] == {pe.NAME: pe.WITHDRAWN} and out["counts"]["file_topic_phrases"] == 2
    assert item_of(run(db, line % (pe.NAME, pe.EMPTY)), "ushel") is None
    assert item_of(run(db, line % ("site-pages.tsv", "a" * 64)), "ushel") is None


def test_erased_journal_is_not_an_error(outside, full, db):
    boss, cid = full
    have = manifest_of(item_of(run(db)))
    db.execute(update(PlatformAuditLog).where(PlatformAuditLog.object_id == str(cid)).values(detail={}))
    db.commit()
    r = boss.get("/api/admin/clients/%s/webmaster-queries" % cid)
    assert r.status_code == 200 and r.json()["sent"] is None
    block(db, outside, "hold")
    assert given(db, have) == pe.WITHDRAWN


def test_record_of_other_client_is_not_ours(outside, db):
    run(db)
    other = second(db, "https://chuzhoi.example")
    assert pe.sent(db, other) is None and pe.last_log(db, outside) is not None


def test_edited_brief_empties_the_file_until_it_is_approved(outside, db):
    """Клиент поправил анкету и еще не одобрил: пока список не собрать заново, прежний не лежит."""
    have = manifest_of(item_of(run(db)))
    brief = db.get(Brief, outside)
    approved, brief.data = brief.data, {**brief.data, "topic": "окна"}
    db.commit()
    assert item_of(run(db, have))["files"] == {pe.NAME: pe.WITHDRAWN}
    db.get(Brief, outside).data = approved
    db.commit()
    assert given(db, holding(have)) == TEXT


def test_deletion_request_empties_the_file(outside, db):
    have = manifest_of(item_of(run(db)))
    db.add(DeletionRequest(client_id=outside, client_ref=str(outside), status="new"))
    db.commit()
    assert other_files(run(db, have)) == {pe.NAME: pe.WITHDRAWN}


def test_temporary_gap_keeps_the_file_but_not_forever(outside, db):
    have = manifest_of(item_of(run(db)))
    put(db, outside, host=SHOP, fetched=now() - timedelta(days=8))
    assert item_of(run(db, have)) is None and given(db) is None
    age(db, qe.KEEP)
    assert given(db, have) == pe.WITHDRAWN


def test_few_phrases_leave_nothing_and_team_sees_it(outside, db):
    put(db, outside, host=SHOP, rows=rows(*COMMON[:2]))
    assert given(db) is None and pe.sent(db, outside)["count"] == 0
    assert given(db) is None and len(journal(db)) == 1


def test_few_phrases_empty_the_file(outside, db):
    have = manifest_of(item_of(run(db)))
    put(db, outside, host=SHOP, rows=rows(*COMMON[:2]))
    age(db, qe.REFRESH + timedelta(minutes=1))
    assert given(db, have) == pe.WITHDRAWN


def second(db, url):
    """Второй внешний клиент с такой же анкетой: выдача ему доходит до запросов только из-за сбоя имени."""
    row = Client(name="Чужой", slug="chuzhoi")
    db.add(row)
    db.flush()
    db.add_all([Site(client_id=row.id, url=url), Connection(client_id=row.id, provider="yandex", provider_uid="y",
                                                            status="active")])
    db.commit()
    return row.id


@pytest.mark.parametrize("host", ["https:shop..ru:443", "https:" + "a" * 70 + ".ru:443"])
def test_bad_domain_gives_nothing_and_takes_back(outside, db, host):
    """Домен не разобрать: название клиента неизвестно, фразы не уходят, а остальной вход доходит."""
    have = manifest_of(item_of(run(db)))
    put(db, outside, host=host, rows=rows(*COMMON))
    out = run(db)
    assert "phrases_error" not in out["counts"] and set(item_of(out)["files"]) == {"brief-public.md", "site-pages.tsv"}
    assert given(db, have) == pe.WITHDRAWN


def test_failure_of_the_other_file_does_not_stop_this_one(outside, db, monkeypatch):
    monkeypatch.setattr(qe, "pending", lambda *_: 1 / 0)
    out = run(db)
    assert out["counts"]["queries_error"] == 1 and item_of(out)["files"][pe.NAME] == TEXT


def test_failure_of_one_client_does_not_stop_the_other(outside, db, monkeypatch):
    other = second(db, "https://chuzhoi.example")
    access.audit(db, None, content_input.EXPORT, other, files=[pe.NAME])  # папка его: канал уже выдавал туда файлы
    db.commit()
    real = pe.withdrawal

    def broken(session, client_id, have):
        if client_id == other:
            raise RuntimeError("секретная фраза")
        return real(session, client_id, have)

    monkeypatch.setattr(pe, "withdrawal", broken)
    have = manifest_of(item_of(run(db)))
    block(db, outside, "hold")
    monkeypatch.setenv("ECHO_WM_QUERIES_EXPORT", "off")
    out = run(db, "chuzhoi\t%s\t%s\n" % (pe.NAME, "a" * 64) + have)
    assert out["counts"]["phrases_error"] == 1 and "секретная" not in str(out)
    assert other_files(out) == {pe.NAME: pe.WITHDRAWN}


def test_team_sees_how_many_phrases_left(outside, full, db):  # noqa: F811
    boss, cid = full
    url = "/api/admin/clients/%s/webmaster-queries" % cid
    assert boss.get(url).json()["sent"] is None
    run(db)
    sent = boss.get(url).json()["sent"]
    assert sent["count"] == 3 and sent["at"]
