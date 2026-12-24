"""Канал текстов для улучшения страниц (Issue #1605, docs/PAGE-IMPROVE.md, раздел 3):
задания в ech-content и ответы обратно."""
import json
from collections import Counter
from datetime import date

import pytest
from sqlalchemy import select, update
from test_page_edit import TITLE, URL, main_file
from test_page_improve import DESCRIPTION, OTHERS, ago, off, rows, st, step  # noqa: F401 - st это фикстура
from test_service_hold import hold

from echo_api import content_input as ci
from echo_api import page_improve as pi
from echo_api.models import Client, PageEditSetting
from echo_api.publishing import __main__ as cli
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
    text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    (folder / name).write_text(text, encoding="utf-8")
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
    def broken(*a):
        raise RuntimeError(URL)
    monkeypatch.setattr(pi, "tasks", broken)
    counts = Counter()
    assert ci._improve(st.db, st.cid, None, counts) is None and counts == {"improve_error": 1}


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


def test_personal_data_stays_on_the_server(st, monkeypatch):  # noqa: F811
    """Абзацы с телефоном, почтой и именем не уходят, страница с ними в заголовке или описании остается человеку."""
    base = {"id": "1", "url": URL, "title": "Кухни на заказ", "description": None, "with_description": True,
            "text": None}
    lines = ["Кухни из массива", "Звоните: +7 912 345-67-89", "Пишите на ivan@shop.example",
             "Мастер Петров Иван Сергеевич", "Замер"]
    asked = [{**base, "text": "\n".join(lines)}, {**base, "id": "2", "title": "Звоните +7 912 345-67-89"},
             {**base, "id": "3", "description": "Пишите на ivan@shop.example"}, {**base, "id": "4"}]
    monkeypatch.setattr(pi, "tasks", lambda db, client_id: asked)
    got = json.loads(ci._improve(st.db, st.cid, None, Counter()))["tasks"]
    assert [(t["id"], t["text"]) for t in got] == [("1", "Кухни из массива\nЗамер"), ("4", "")]


def test_keep_as_is_closes_the_task(st, tmp_path):  # noqa: F811
    """Ответ «оставить как есть» (scripts/check_improve.kept): страница прежняя, задание снято."""
    step(st)
    t, before = task(st), main_file(st)
    folder = put(tmp_path, "%s.json" % TODAY, answers(good(st, title=t["title"], description=t["description"])))
    assert load(st, folder)[0][1] == "improve_loaded"
    step(st)
    assert URL not in {x["url"] for x in pi.tasks(st.db, st.cid)} and main_file(st) == before
