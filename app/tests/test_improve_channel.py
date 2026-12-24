"""Канал текстов для улучшения страниц (Issue #1605, docs/PAGE-IMPROVE.md, раздел 3):
задания в ech-content и ответы обратно."""
import json
from collections import Counter
from datetime import date, timedelta

import pytest
from sqlalchemy import select, text, update
from test_page_edit import (
    PATH,
    TITLE,
    URL,
    main_file,
    told_only_about_articles,  # noqa: F401 - фикстура для всех тестов файла
)
from test_page_improve import BODY, DESCRIPTION, OTHERS, ago, off, rows, st, step  # noqa: F401 - st это фикстура
from test_service_hold import hold

from echo_api import content_input as ci
from echo_api import page_edit as pe
from echo_api import page_improve as pi
from echo_api.models import Client, PageEditSetting
from echo_api.publishing import __main__ as cli
from echo_api.publishing import live_page
from echo_api.publishing.importer import import_release
from echo_api.publishing.improve_answers import import_client_answers

TODAY = date.today()


def slug(e):
    return e.db.scalar(select(Client.slug).where(Client.id == e.cid))


def task(e, url=URL):
    return next(t for t in pi.tasks(e.db, e.cid) if t["url"] == url)


def good(e, url=URL, **over):
    return {"id": task(e, url)["id"], "title": TITLE, "description": DESCRIPTION, "sensitive": False, **over}


def put(root, name, body, client="kuhni"):
    folder = root / "content" / client / "improve"
    folder.mkdir(parents=True, exist_ok=True)
    body = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    (folder / name).write_text(body, encoding="utf-8")
    return root / "content" / client


def answers(*items):
    return {"schema": 1, "answers": list(items)}


def load(e, folder, **kw):
    e.db.rollback()
    return [(r.path, r.status, r.reason) for r in import_client_answers(e.deps.factory(), slug(e), folder, **kw)]


def test_text_goes_out_and_comes_back_to_the_site(st, tmp_path):  # noqa: F811
    step(st)
    counts = Counter()
    out = ci._improve(st.db, st.cid, None, counts)
    body = json.loads(out)
    assert body["schema"] == 1 and {t["url"] for t in body["tasks"]} == {URL, *OTHERS} and not counts
    assert set(body["tasks"][0]) == {"id", "url", "title", "description", "with_description", "text"}
    assert ci._improve(st.db, st.cid, ci.sha256(out), counts) is None  # повтор файла не выдает
    folder = put(tmp_path, "%s.json" % TODAY, answers(good(st)))
    st.db.rollback()
    assert load(st, folder) == [("improve/%s.json" % TODAY, "improve_loaded", "ready 1")]
    assert URL not in {t["url"] for t in json.loads(ci._improve(st.db, st.cid, ci.sha256(out), counts))["tasks"]}
    st.db.rollback()
    # снимок доставки полный, файл приходит снова
    assert load(st, folder) == [("improve/%s.json" % TODAY, "improve_unchanged", "")]
    step(st)
    assert TITLE.encode() in main_file(st)


def test_no_permission_or_service_empties_the_file(st):  # noqa: F811
    step(st)
    counts, empty = Counter(), ci.improve_text([])
    have = ci.sha256(ci._improve(st.db, st.cid, None, counts))
    assert ci._improve(st.db, st.cid, have, counts, served=False) == empty
    off(st)
    assert ci._improve(st.db, st.cid, have, counts) == empty
    assert ci._improve(st.db, st.cid, ci.sha256(empty), counts) is None
    assert ci._improve(st.db, st.cid, None, counts) is None


def test_failure_does_not_stop_the_rest_of_the_input(st, monkeypatch):  # noqa: F811
    def broken(db, client_id):
        db.execute(text("select 1/0"))
    monkeypatch.setattr(pi, "tasks", broken)
    counts = Counter()
    assert ci._improve(st.db, st.cid, None, counts) is None and counts == {"improve_error": 1}
    assert st.db.scalar(select(1)) == 1  # сбой в базе не испортил общую транзакцию


@pytest.mark.parametrize("body,why", [
    ("{", "bad_json"), ("[" * 100000, "bad_json"), ([], "bad_schema"), ({"schema": 2, "answers": []}, "bad_schema"),
    ({"schema": 1, "answers": {}}, "bad_schema"), ({"schema": 1, "answers": [{}] * 101}, "too_many"),
    (" " * (256 * 1024 + 1), "too_large"),
])
def test_wrong_file_does_not_stop_the_good_one(st, tmp_path, body, why):  # noqa: F811
    step(st)
    put(tmp_path, "%s.json" % TODAY, body)
    folder = put(tmp_path, "%s-2.json" % TODAY, answers(good(st)))
    assert sorted(load(st, folder)) == sorted([("improve/%s.json" % TODAY, "improve_skipped", why),
                                              ("improve/%s-2.json" % TODAY, "improve_loaded", "ready 1")])


def test_only_fresh_files_with_right_names_are_read(st, tmp_path):  # noqa: F811
    step(st)
    item = answers(good(st))
    for name in ("2026-02-30.json", "2020-01-01.json", "%s-0.json" % TODAY, "%s.json.bak" % TODAY, "notes.json"):
        folder = put(tmp_path, name, item)
    (folder / "improve" / ("%s-3.json" % TODAY)).symlink_to(folder / "improve" / "notes.json")
    assert load(st, folder) == [("improve/%s-3.json" % TODAY, "improve_skipped", "not_a_file")]
    assert rows(st)[0].status == "asked"
    assert load(st, tmp_path / "content" / "net-takogo") == []
    real = put(tmp_path, "%s.json" % TODAY, item, client="drugoy") / "improve"
    (tmp_path / "content" / "ssylka").mkdir()
    (tmp_path / "content" / "ssylka" / "improve").symlink_to(real)
    assert load(st, tmp_path / "content" / "ssylka") == []


@pytest.mark.parametrize("days,taken", [(16, True), (17, False)])
def test_file_is_read_while_its_task_can_be_open(st, tmp_path, days, taken):  # noqa: F811
    step(st)
    folder = put(tmp_path, "%s.json" % (TODAY - timedelta(days=days)), answers(good(st)))
    assert bool(load(st, folder, today=TODAY)) is taken


def test_answers_wait_while_the_client_is_on_hold(st, tmp_path):  # noqa: F811
    step(st)
    folder = put(tmp_path, "%s.json" % TODAY, answers(good(st)))
    hold(st.db, st.cid, "suspended")
    assert load(st, folder) == [("improve/%s.json" % TODAY, "improve_skipped", "service_hold")]
    assert rows(st)[0].status == "asked"


def test_answer_in_the_folder_of_another_client_changes_nothing(st, tmp_path):  # noqa: F811
    step(st)
    folder = put(tmp_path, "%s.json" % TODAY, answers(good(st)), client="chuzhoy")
    st.db.add(Client(slug="chuzhoy", name="Чужой"))
    st.db.commit()
    got = import_client_answers(st.deps.factory(), "chuzhoy", folder)
    assert [r.status for r in got] == ["improve_unchanged"] and rows(st)[0].status == "asked"
    assert [r.reason for r in import_client_answers(st.deps.factory(), "neizvestnyy", folder)] == ["client_missing"]


def test_earlier_permission_does_not_take_answers(st, tmp_path):  # noqa: F811
    step(st)
    folder = put(tmp_path, "%s.json" % TODAY, answers(good(st)))
    st.db.execute(update(PageEditSetting).values(version="2026-12-23.1"))
    st.db.commit()
    assert load(st, folder)[0][2] == "auto_not_allowed 1" and rows(st)[0].status == "asked"


def test_delivery_reads_answers_only_from_the_closed_repository(st, tmp_path, capsys):  # noqa: F811
    step(st)
    name = slug(st)
    put(tmp_path, "%s.json" % TODAY, answers(good(st)), client=name)
    st.db.rollback()
    kw = {"merge_sha": "c" * 40}
    import_release(st.deps.factory(), tmp_path / "content", **kw)  # релиз кода ответов не несет
    import_release(st.deps.factory(), tmp_path / "content", topic_sets=True, dry_run=True, **kw)
    assert rows(st)[0].status == "asked"
    out = import_release(st.deps.factory(), tmp_path / "content", topic_sets=True, **kw)
    assert rows(st)[0].status == "ready"
    assert cli._print_reports(out, False) == 0 and "итого: improve_loaded 1" in capsys.readouterr().out


def test_database_failure_is_red_and_does_not_name_the_client(st, tmp_path, monkeypatch, capsys):  # noqa: F811
    step(st)
    folder = put(tmp_path, "%s.json" % TODAY, answers(good(st)))

    def broken(*a):
        raise RuntimeError("секрет")
    monkeypatch.setattr(pi, "accept", broken)
    got = import_client_answers(st.deps.factory(), slug(st), folder)
    assert [(r.status, r.reason) for r in got] == [("improve_error", "RuntimeError")]
    assert cli._print_reports({"x": got}, False) == 1 and "секрет" not in capsys.readouterr().out


def test_old_answer_after_the_task_was_asked_again(st, tmp_path):  # noqa: F811
    """Задание сняли без ответа и просят заново: у него новый номер, прежний ответ к нему не подходит."""
    step(st)
    folder = put(tmp_path, "%s.json" % TODAY, answers(good(st)))
    st.db.execute(update(pi.PageImprove).values(status="stopped", reason="no_text", ended_at=pi.now()))
    st.db.commit()
    ago(st, 15)
    step(st)
    assert load(st, folder)[0][1] == "improve_unchanged" and [r.status for r in rows(st)] == ["stopped", "asked"]


PERSONAL = ("Звоните: +7 912 345-67-89", "Пишите на ivan@shop.example", "Мастер Петров Иван Сергеевич",
            "Отзыв Ивана Петрова о ремонте кухни")


def page_file_with(e, url, title="Кухни", description="Старое описание", extra="", ext=".md"):
    path = PATH.replace("kak-vybrat", url.rstrip("/").rsplit("/", 1)[1])
    files = e.gh.branches["main"]["files"]
    body = files.pop(path).decode().split("---\n", 2)[2]
    data = "---\ntitle: %s\ndescription: %s\n---\n%s%s" % (title, description, body, extra)
    e.gh.foreign_file(path.replace(".md", ext), data.encode())


def test_personal_data_stays_on_the_server(st):  # noqa: F811
    """Абзацы с телефоном, почтой и именем не уходят. Персональное в заголовке или описании: страница остается человеку,
    места среди ждущих ответа не занимает и больше не запрашивается."""
    page_file_with(st, URL, extra="".join("\n%s\n" % p for p in PERSONAL))
    page_file_with(st, OTHERS[0], title=PERSONAL[3])
    page_file_with(st, OTHERS[1], description=PERSONAL[1])
    step(st)
    sent = ci._improve(st.db, st.cid, None, Counter())
    assert BODY in task(st)["text"] and not any(p in sent for p in PERSONAL)
    assert {t["url"] for t in json.loads(sent)["tasks"]} == {URL, *OTHERS[2:]}
    assert [(rows(st, u)[0].status, rows(st, u)[0].reason) for u in OTHERS[:2]] == [("stopped", "personal")] * 2
    for _ in range(2):  # заданию без ответа вышел срок, потом срок до нового запроса
        ago(st, 400)
        step(st)
    assert [len(rows(st, u)) for u in (URL, *OTHERS[:2])] == [2, 1, 1]


@pytest.mark.parametrize("ext,extra", [(".md", "\n<!-- more -->\n"), (".md", "\n<pre>\nкод\n</pre>\n"), (".mdx", "")])
def test_file_that_is_hard_to_read_gives_its_own_blocks(st, ext, extra):  # noqa: F811
    """Абзацев не разобрать: берем куски файла, а не видимый текст страницы. В нем подвал, строчные буквы и имена."""
    page_file_with(st, URL, extra=extra + "".join("\n%s\n" % p for p in PERSONAL), ext=ext)
    seen = " ".join(["Меню", BODY, BODY.replace("60", "45"), *PERSONAL, "Отзыв: Мария Иванова. +7 912 000-00-00"])
    st.deps.heads[URL] = live_page.Head(live_page.OK, "Кухни", "Старое описание", text=live_page.norm_text(seen))
    step(st)
    assert task(st)["text"] == pe.PARAGRAPH.join((BODY, BODY.replace("60", "45")))


def test_only_paragraphs_of_the_body_are_sent(st):  # noqa: F811
    """Абзацы разобраны: списки к ним не добавляем. Куски неразобранного файла начинаются после шапки, даже если
    страница показывает ее целиком."""
    item, shown = "- Доставка по городу", " ".join((BODY, BODY.replace("60", "45")))
    page_file_with(st, URL, extra="\n%s\n" % item)
    page_file_with(st, OTHERS[0], ext=".mdx")
    st.deps.heads[URL] = live_page.Head(live_page.OK, "Кухни", "Старое описание",
                                        text=live_page.norm_text(shown + item))
    st.deps.heads[OTHERS[0]] = live_page.Head(live_page.OK, "Кухни", "Старое описание", text=live_page.norm_text(
        "--- title: Кухни description: Старое описание --- " + shown))
    step(st)
    texts = {t["url"]: t["text"] for t in pi.tasks(st.db, st.cid)}
    assert texts[URL] == texts[OTHERS[0]] == pe.PARAGRAPH.join((BODY, BODY.replace("60", "45")))


def test_page_whose_text_is_not_in_the_file_is_not_sent(st):  # noqa: F811
    st.deps.heads[URL] = live_page.Head(live_page.OK, "Кухни", "Старое описание",
                                        text=live_page.norm_text("Другой текст. " * 40 + PERSONAL[2]))
    step(st)
    assert (rows(st)[0].status, rows(st)[0].reason) == ("stopped", "short_text")
    assert URL not in {t["url"] for t in pi.tasks(st.db, st.cid)}


def test_page_asked_before_the_rule_is_cleaned_on_the_way_out(st):  # noqa: F811
    step(st)
    st.db.execute(update(pi.PageImprove).where(pi.PageImprove.url == URL).values(
        page_text=pe.PARAGRAPH.join((BODY, *PERSONAL))))
    st.db.execute(update(pi.PageImprove).where(pi.PageImprove.url == OTHERS[0]).values(before_title=PERSONAL[3]))
    st.db.commit()
    assert task(st)["text"] == BODY and OTHERS[0] not in {t["url"] for t in pi.tasks(st.db, st.cid)}


def test_page_asked_in_the_old_form_is_asked_again(st):  # noqa: F811
    """До решения 1625 текст страницы брали одной строкой строчными буквами: имен в нем не найти, наружу он не идет."""
    step(st)
    first = rows(st)[0].id
    st.db.execute(update(pi.PageImprove).where(pi.PageImprove.url == URL).values(
        page_text=live_page.norm_text(BODY + " Отзыв: Мария Иванова.")))
    st.db.commit()
    assert URL not in {t["url"] for t in pi.tasks(st.db, st.cid)} and len(pi.tasks(st.db, st.cid)) == len(OTHERS)
    step(st)
    assert rows(st)[0].id != first and BODY in task(st)["text"]


@pytest.mark.parametrize("last", [PERSONAL[2], "", "Конец."])
def test_page_written_without_capitals_is_not_asked_every_time(st, monkeypatch, last):  # noqa: F811
    """Заглавных в сохраненном тексте нет: абзац с ними персональный или не поместился. Страницу не читаем по кругу."""
    small = BODY.lower() + pe.PARAGRAPH + BODY.replace("60", "45").lower()
    monkeypatch.setattr(pi, "TEXT_MAX", len(small))
    monkeypatch.setattr(pe, "_article_text", lambda page, head: small + pe.PARAGRAPH + last)
    for _ in range(3):
        step(st)
    assert [(r.status, r.reason) for r in rows(st)] == [("stopped", "short_text")]


def test_keep_as_is_closes_the_task(st, tmp_path):  # noqa: F811
    """Ответ «оставить как есть» (scripts/check_improve.kept): страница прежняя, задание снято."""
    step(st)
    t, before = task(st), main_file(st)
    folder = put(tmp_path, "%s.json" % TODAY, answers(good(st, title=t["title"], description=t["description"])))
    assert load(st, folder)[0][1] == "improve_loaded"
    step(st)
    assert URL not in {x["url"] for x in pi.tasks(st.db, st.cid)} and main_file(st) == before
