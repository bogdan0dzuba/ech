"""Решение по файлам блога echo-ai.tech перед выкладкой (решение 895, часть 5а; docs/SITE-REPO-ISOLATION.md, раздел 3).
Чистая функция decide и загрузка фактов из настоящего PostgreSQL: наши публикации, снятые статьи, решения человека."""
import hashlib
import io
import json
import uuid

import pytest
from sqlalchemy import select, text
from test_publisher import make_client, make_user, new_article, pub

from echo_api import site_blog as sb
from echo_api.models import RepoAccess, RepoBlobApproval

SITE = "https://echo-ai.tech"
FORMAT = {"generator": "custom", "dir": "blog", "file": "{slug}.md", "url": SITE + "/blog/{slug}/",
          "fields": {"title": "title", "description": "description", "date": "date", "updated": "updated",
                     "slug": "slug"},
          "static": {"status": "published"}, "body": "markdown"}
B1, B2, B3, B4 = ("1" * 40, "2" * 40, "3" * 40, "4" * 40)


# ---------- чистая функция ----------

def F(**kw):
    return sb.Facts(client_id="c", **kw)


def test_unchanged_files_go_out_without_new_decision():
    d = sb.decide({"blog/a.md": B1}, {"blog/a.md": B1}, F())
    assert d.tree == {"blog/a.md": B1} and d.held == []


def test_new_file_goes_out_only_when_ours_or_approved():
    head = {"blog/a.md": B1, "blog/b.md": B2, "blog/c.md": B3}
    d = sb.decide(head, {}, F(ours={"blog/a.md": B1}, approved={("blog/b.md", "", B2)}))
    assert d.tree == {"blog/a.md": B1, "blog/b.md": B2}
    assert d.held == [("blog/c.md", "new", "", B3)]


def test_our_blob_at_another_path_is_not_ours():
    d = sb.decide({"blog/drugaya.md": B1}, {}, F(ours={"blog/a.md": B1}))
    assert d.tree == {} and d.held == [("blog/drugaya.md", "new", "", B1)]


def test_foreign_edit_keeps_deployed_version():
    d = sb.decide({"blog/a.md": B2}, {"blog/a.md": B1}, F(ours={"blog/a.md": B1}))
    assert d.tree == {"blog/a.md": B1} and d.source == {"blog/a.md": "deployed"}
    assert d.held == [("blog/a.md", "edit", B1, B2)]


def test_deletion_only_for_withdrawn_or_approved():
    deployed = {"blog/a.md": B1, "blog/b.md": B2, "blog/c.md": B3}
    d = sb.decide({}, deployed, F(withdrawn={"blog/a.md"}, approved={("blog/b.md", B2, "")}))
    assert d.tree == {"blog/c.md": B3} and d.held == [("blog/c.md", "delete", B3, "")]


def test_approval_of_other_blob_does_not_open_edit():
    d = sb.decide({"blog/a.md": B3}, {"blog/a.md": B1}, F(approved={("blog/a.md", B1, B2)}))
    assert d.tree == {"blog/a.md": B1} and d.held == [("blog/a.md", "edit", B1, B3)]


# приемка «сломай» PR 981, Ж1-Ж3: одобрение действует только на переход «выложенная версия -> версия вершины»

def test_deletion_approval_is_bound_to_deleted_version():
    # когда-то одобрено удаление версии B1; теперь по пути выложена наша новая статья B2: удаление снова ждет решения
    f = F(ours={"blog/a.md": B2}, approved={("blog/a.md", B1, "")})
    d = sb.decide({}, {"blog/a.md": B2}, f)
    assert d.tree == {"blog/a.md": B2} and d.held == [("blog/a.md", "delete", B2, "")]


def test_old_approved_edit_does_not_revert_newer_version():
    # одобрена правка B1 -> B2; потом выложена наша B3; ключ возвращает B2: другой переход, держится
    f = F(ours={"blog/a.md": B3}, approved={("blog/a.md", B1, B2)})
    d = sb.decide({"blog/a.md": B2}, {"blog/a.md": B3}, f)
    assert d.tree == {"blog/a.md": B3} and d.held == [("blog/a.md", "edit", B3, B2)]
    # тот же переход, что одобрен, выходит
    d = sb.decide({"blog/a.md": B2}, {"blog/a.md": B1}, f)
    assert d.tree == {"blog/a.md": B2} and d.held == []


def test_our_version_deleted_by_human_does_not_return_by_itself():
    # человек одобрил удаление нашей версии B1; ключ возвращает тот же файл: ждет нового решения
    f = F(ours={"blog/a.md": B1}, approved={("blog/a.md", B1, "")})
    d = sb.decide({"blog/a.md": B1}, {}, f)
    assert d.tree == {} and d.held == [("blog/a.md", "new", "", B1)]
    # новое решение на возврат открывает его, если оно позже одобренного удаления
    f.approved.add(("blog/a.md", "", B1))
    f.approved_at.update({("blog/a.md", B1, ""): 1.0, ("blog/a.md", "", B1): 2.0})
    assert sb.decide({"blog/a.md": B1}, {}, f).tree == {"blog/a.md": B1}


def test_approved_file_deleted_by_human_does_not_return_by_old_approval():
    # Issue #993, Ж8: человек одобрил новый чужой файл ("" -> B1), потом его удаление (B1 -> ""); ключ кладет B1 снова
    f = F(approved={("blog/x.md", "", B1), ("blog/x.md", B1, "")},
          approved_at={("blog/x.md", "", B1): 1.0, ("blog/x.md", B1, ""): 2.0})
    d = sb.decide({"blog/x.md": B1}, {}, f)
    assert d.tree == {} and d.held == [("blog/x.md", "new", "", B1)]
    # возврат одобрен снова, позже удаления: выходит
    f.approved_at[("blog/x.md", "", B1)] = 3.0
    assert sb.decide({"blog/x.md": B1}, {}, f).tree == {"blog/x.md": B1}
    # то же для правки: одобрена B1 -> B2, затем удаление B2; ключ возвращает B2 поверх выложенной B1
    f = F(approved={("blog/x.md", B1, B2), ("blog/x.md", B2, "")},
          approved_at={("blog/x.md", B1, B2): 1.0, ("blog/x.md", B2, ""): 2.0})
    d = sb.decide({"blog/x.md": B2}, {"blog/x.md": B1}, f)
    assert d.tree == {"blog/x.md": B1} and d.held == [("blog/x.md", "edit", B1, B2)]


def test_equal_times_hold():
    # Н5 приемки «сломай» PR 1006: возврат и удаление одобрены в одно время: порядок неизвестен, файл держится
    f = F(approved={("blog/x.md", "", B1), ("blog/x.md", B1, "")},
          approved_at={("blog/x.md", "", B1): 2.0, ("blog/x.md", B1, ""): 2.0})
    assert sb.decide({"blog/x.md": B1}, {}, f).held == [("blog/x.md", "new", "", B1)]
    d = sb.decide({}, {"blog/x.md": B1}, f)
    assert d.tree == {"blog/x.md": B1} and d.held == [("blog/x.md", "delete", B1, "")]


def test_deletion_after_return_needs_new_decision():
    # Н1 приемки «сломай» PR 1006 (зеркало Ж8): новый файл одобрен (1), удаление (2), возврат (3); новое удаление
    # по старому одобрению (2) не проходит, файл держится до решения
    f = F(approved={("blog/x.md", "", B1), ("blog/x.md", B1, "")},
          approved_at={("blog/x.md", "", B1): 3.0, ("blog/x.md", B1, ""): 2.0})
    d = sb.decide({}, {"blog/x.md": B1}, f)
    assert d.tree == {"blog/x.md": B1} and d.held == [("blog/x.md", "delete", B1, "")]
    # удаление одобрено снова, позже возврата: проходит
    f.approved_at[("blog/x.md", B1, "")] = 4.0
    assert sb.decide({}, {"blog/x.md": B1}, f).tree == {}
    # наша версия без одобренного прихода: одобренное удаление действует
    f = F(ours={"blog/a.md": B1}, approved={("blog/a.md", B1, "")}, approved_at={("blog/a.md", B1, ""): 1.0})
    assert sb.decide({}, {"blog/a.md": B1}, f).tree == {}


def test_arrival_of_same_version_at_other_path_does_not_block_deletion():
    # хвост приемки PR 1006 (Issue #993): приход той же версии B1 по другому пути (копия файла) позже одобренного
    # удаления не держит удаление этого пути; приход по этому пути держит
    f = F(approved={("blog/x.md", B1, ""), ("blog/kopiya.md", "", B1)},
          approved_at={("blog/x.md", B1, ""): 2.0, ("blog/kopiya.md", "", B1): 3.0})
    assert sb.decide({}, {"blog/x.md": B1}, f).tree == {}
    f.approved.add(("blog/x.md", B2, B1))
    f.approved_at[("blog/x.md", B2, B1)] = 3.0
    d = sb.decide({}, {"blog/x.md": B1}, f)
    assert d.tree == {"blog/x.md": B1} and d.held == [("blog/x.md", "delete", B1, "")]


def test_manifest_hash_is_sha1_of_sorted_lines():
    files = {"blog/b.md": B2, "blog/a.md": B1}
    text_ = "%s blog/a.md\n%s blog/b.md\n" % (B1, B2)
    assert sb.manifest_text(files) == text_
    assert sb.manifest_hash(files) == hashlib.sha1(text_.encode()).hexdigest()
    assert sb.manifest_hash({}) == hashlib.sha1(b"").hexdigest()


def test_parse_lines_skips_non_blog_paths_and_refuses_bad_input():
    got = sb.parse_lines("H %s blog/a.md\nH %s README.md\nH %s blog/sub/x.md\nD %s blog/a.md\n" % (B1, B2, B2, B3),
                         ("D", "H"))
    assert got == {"H": {"blog/a.md": B1}, "D": {"blog/a.md": B3}}
    for bad in ("H zz blog/a.md\n", "X %s blog/a.md\n" % B1, "H %s blog/a.md\nH %s blog/a.md\n" % (B1, B2),
                "H %s blog/a b.md\n" % B1, "H %s\n" % B1):
        with pytest.raises(sb.InputError):
            sb.parse_lines(bad, ("D", "H"))
    assert sb.blog_path("blog/" + "a" * 140 + ".md") is True
    assert sb.blog_path("blog/" + "a" * 143 + ".md") is False
    for p in ("blog/A.md", "blog/-a.md", "blog/a--b.md", "blog/a.MD", "../blog/a.md", "blog/a.md/x"):
        assert sb.blog_path(p) is False, p


def test_digest_changes_with_every_decision_kind():
    base = F(ours={"blog/a.md": B1})
    seen = {base.digest()}
    for f in (F(ours={"blog/a.md": B2}), F(ours={"blog/a.md": B1}, withdrawn={"blog/b.md"}),
              F(ours={"blog/a.md": B1}, approved={("blog/b.md", "", B2)}),
              F(ours={"blog/a.md": B1}, approved={("blog/b.md", B2, "")}),
              F(ours={"blog/a.md": B1}, approved={("blog/b.md", B3, B2)}), sb.Facts(ours={"blog/a.md": B1})):
        assert f.digest() not in seen
        seen.add(f.digest())


# ---------- факты из базы ----------

def blog_client(db, fmt=FORMAT):
    cid = make_client(db, slug="echo-ai", site=SITE)
    db.execute(text("UPDATE site SET engine = 'static' WHERE client_id = :c"), {"c": cid})
    db.add(RepoAccess(client_id=cid, status="active", method="app", repo="o/echo-ai-blog", installation_id=7,
                      repository_id=sb.REPO_ID, format=fmt, consented_at=sb.now()))
    db.commit()
    return cid


def published(db, cid, slug, blob, status="published"):
    aid = new_article(db, cid, slug=slug)
    p = pub(db, aid)
    p.status, p.repo_blob_sha = status, blob
    db.commit()
    return aid


def test_facts_from_publications_withdrawals_and_approvals(db):
    cid = blog_client(db)
    published(db, cid, "pervaya", B1)
    published(db, cid, "vtoraya", B2, status="awaiting")
    published(db, cid, "tretya", B3, status="failed")         # не вышла: не наша версия
    snyata = published(db, cid, "snyataya", B4)
    db.execute(text("UPDATE article SET withdrawn_at = now() WHERE id = :a"), {"a": snyata})
    db.add_all([RepoBlobApproval(client_id=cid, repository_id=sb.REPO_ID, path="blog/x.md", blob_sha=B1,
                                 state="approved", decided_at=sb.now()),
                RepoBlobApproval(client_id=cid, repository_id=sb.REPO_ID, path="blog/y.md", base_sha=B3, blob_sha="",
                                 state="approved", decided_at=sb.now()),
                RepoBlobApproval(client_id=cid, repository_id=sb.REPO_ID, path="blog/z.md", blob_sha=B2,
                                 state="pending"),
                RepoBlobApproval(client_id=cid, repository_id=sb.REPO_ID, path="blog/w.md", blob_sha=B2,
                                 state="rejected", decided_at=sb.now())])
    db.commit()
    f = sb.load_facts(db)
    assert f.client_id == cid
    assert f.ours == {"blog/pervaya.md": B1, "blog/vtoraya.md": B2}
    assert f.withdrawn == {"blog/snyataya.md"}
    assert f.approved == {("blog/x.md", "", B1), ("blog/y.md", B3, "")}


def test_no_client_and_no_format_give_no_ours(db):
    assert sb.load_facts(db) == sb.Facts()
    cid = blog_client(db, fmt=None)
    published(db, cid, "pervaya", B1)
    f = sb.load_facts(db)
    assert f.client_id == cid and f.ours == {}


def test_other_repository_and_other_client_do_not_count(db):
    cid = blog_client(db)
    other = make_client(db, slug="drugoj", site="https://drugoj.example")
    db.add(RepoBlobApproval(client_id=other, repository_id=sb.REPO_ID, path="blog/x.md", blob_sha=B1,
                            state="approved", decided_at=sb.now()))
    db.add(RepoBlobApproval(client_id=cid, repository_id=42, path="blog/x.md", blob_sha=B2,
                            state="approved", decided_at=sb.now()))
    db.commit()
    assert sb.load_facts(db).approved == set()


def test_revoked_access_keeps_no_client(db):
    """Отключенный доступ стирает номер репозитория: наших файлов нет, все новое держится, выложенное остается."""
    cid = blog_client(db)
    published(db, cid, "pervaya", B1)
    db.execute(text("UPDATE repo_access SET status = 'revoked', repo = NULL, installation_id = NULL, "
                    "repository_id = NULL, consented_at = NULL"))
    db.commit()
    f = sb.load_facts(db)
    assert f == sb.Facts()
    d = sb.decide({"blog/pervaya.md": B1, "blog/b.md": B2}, {"blog/pervaya.md": B1}, f)
    assert d.tree == {"blog/pervaya.md": B1} and d.held == [("blog/b.md", "new", "", B2)]
    assert sb.record_held(db, f, d.held) == (0, 0)


def test_repo_bound_to_two_clients_refuses_decision(db, monkeypatch):
    """В базе один клиент на номер репозитория (uq_repo_access_repository); если правило снимут, решения нет."""
    class Two:
        def scalars(self, _q):
            return iter([uuid.uuid4(), uuid.uuid4()])
    with pytest.raises(sb.Ambiguous):
        sb.load_facts(Two())


# ---------- команды ----------

def run(db, cmd, lines, monkeypatch, capsys):
    rc = sb.run(db, cmd, "".join(ln + "\n" for ln in lines))
    return rc, json.loads(capsys.readouterr().out)


def test_decide_records_held_once_and_keeps_rejected(db, monkeypatch, capsys):
    cid = blog_client(db)
    published(db, cid, "pervaya", B1)
    lines = ["D %s blog/pervaya.md" % B1, "H %s blog/pervaya.md" % B2, "H %s blog/chuzhaya.md" % B3,
             "H %s README.md" % B4]
    rc, out = run(db, "decide", lines, monkeypatch, capsys)
    assert rc == 0 and out["schema"] == 1 and out["client"] is True and out["new_pending"] == 2
    assert out["tree"] == [["blog/pervaya.md", B1, "deployed"]]
    assert out["held"] == [["blog/chuzhaya.md", "new", "", B3], ["blog/pervaya.md", "edit", B1, B2]]
    assert out["pending_capped"] == 0
    assert out["manifest"] == out["deployed"] == sb.manifest_hash({"blog/pervaya.md": B1})
    rows = db.scalars(select(RepoBlobApproval).order_by(RepoBlobApproval.path)).all()
    assert [(r.path, r.base_sha, r.blob_sha, r.state, r.client_id) for r in rows] == [
        ("blog/chuzhaya.md", "", B3, "pending", cid), ("blog/pervaya.md", B1, B2, "pending", cid)]
    # повтор: новых строк нет; отклоненное не возвращается в pending
    db.execute(text("UPDATE repo_blob_approval SET state = 'rejected', decided_at = now() "
                    "WHERE path = 'blog/chuzhaya.md'"))
    db.commit()
    rc, out = run(db, "decide", lines, monkeypatch, capsys)
    assert rc == 0 and out["new_pending"] == 0
    states = dict(db.execute(select(RepoBlobApproval.path, RepoBlobApproval.state)).all())
    assert states == {"blog/chuzhaya.md": "rejected", "blog/pervaya.md": "pending"}


def test_approval_releases_file_and_changes_digest(db, monkeypatch, capsys):
    cid = blog_client(db)
    lines = ["H %s blog/chuzhaya.md" % B3]
    _, before = run(db, "decide", lines, monkeypatch, capsys)
    assert before["tree"] == [] and before["held"] == [["blog/chuzhaya.md", "new", "", B3]]
    uid = make_user(db)
    db.execute(text("UPDATE repo_blob_approval SET state = 'approved', decided_at = now(), decided_by = :u"),
               {"u": uid})
    db.commit()
    _, after = run(db, "decide", lines, monkeypatch, capsys)
    assert after["tree"] == [["blog/chuzhaya.md", B3, "head"]] and after["held"] == []
    assert after["decisions"] != before["decisions"]
    assert db.get(RepoBlobApproval, db.scalar(select(RepoBlobApproval.id))).client_id == cid


def test_verify_accepts_only_decided_manifest(db, monkeypatch, capsys):
    cid = blog_client(db)
    published(db, cid, "pervaya", B1)
    rc, out = run(db, "verify", ["M %s blog/pervaya.md" % B1], monkeypatch, capsys)
    assert rc == 0 and out["ok"] is True
    # чужой файл в перечне сборки: отказ
    rc, out = run(db, "verify", ["M %s blog/pervaya.md" % B1, "M %s blog/chuzhaya.md" % B2], monkeypatch, capsys)
    assert rc == 4 and out["ok"] is False and out["held"] == [["blog/chuzhaya.md", "new", "", B2]]
    # удаление выложенного без снятия статьи: отказ
    rc, out = run(db, "verify", ["D %s blog/pervaya.md" % B1], monkeypatch, capsys)
    assert rc == 4
    # выложенный файл без изменений выходит, даже если публикацию уже сменили
    rc, out = run(db, "verify", ["D %s blog/staraya.md" % B3, "M %s blog/staraya.md" % B3], monkeypatch, capsys)
    assert rc == 0
    # verify ничего не пишет в очередь
    assert db.scalar(select(RepoBlobApproval.id)) is None


def test_new_pending_rows_are_capped_per_round(db, monkeypatch, capsys):
    """Ж4: не больше MAX_NEW_PENDING новых строк за круг, остальное держится."""
    blog_client(db)
    monkeypatch.setattr(sb, "MAX_NEW_PENDING", 3)
    lines = ["H %040x blog/f%d.md" % (i + 1, i) for i in range(5)]
    rc, out = run(db, "decide", lines, monkeypatch, capsys)
    assert rc == 0 and out["new_pending"] == 3 and out["pending_capped"] == 2 and out["tree"] == []
    assert len(out["held"]) == 5
    rc, out = run(db, "decide", lines, monkeypatch, capsys)   # известные строки обновляются, новых еще 2
    assert out["new_pending"] == 2 and out["pending_capped"] == 0
    assert db.scalar(text("SELECT count(*) FROM repo_blob_approval")) == 5


def test_approval_row_rejects_no_change(db):
    cid = blog_client(db)
    for base, blob in (("", ""), (B1, B1), ("x", B1)):
        db.add(RepoBlobApproval(client_id=cid, repository_id=sb.REPO_ID, path="blog/a.md", base_sha=base,
                                blob_sha=blob))
        with pytest.raises(Exception):
            db.commit()
        db.rollback()


def test_main_codes(db, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("H zz blog/a.md\n"))
    assert sb.main(["decide"]) == 2
    assert sb.main(["drop"]) == 2
    monkeypatch.setattr("sys.stdin", io.StringIO("x" * (4 * 1024 * 1024 + 1)))
    assert sb.main(["decide"]) == 2
    monkeypatch.setattr(sb, "load_facts", lambda db: (_ for _ in ()).throw(sb.Ambiguous("repo_many_clients")))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert sb.main(["decide"]) == 3


# ---------- часть 5в: очередь «Ждет решения» и оповещение ----------

REAL_ALERT = sb._alert


@pytest.fixture(autouse=True)
def alerts_sent(monkeypatch):
    sent = []
    monkeypatch.setattr(sb, "_alert", lambda added, capped: sent.append((added, capped)))
    return sent


def test_returned_after_approved_deletion_is_asked_again(db, monkeypatch, capsys, alerts_sent):
    """Issue #993, Ж8: одобрен новый файл, затем его удаление; ключ кладет файл снова: прежнее одобрение строки
    становится вопросом заново (pending), файл держится; повторное одобрение выпускает его."""
    blog_client(db)
    uid = make_user(db)
    lines = ["H %s blog/x.md" % B1]
    run(db, "decide", lines, monkeypatch, capsys)
    row = db.scalar(select(RepoBlobApproval))
    sb.decide_file(db, row.id, "approve", user_id=uid, at=sb.now(), confirmed=True)
    db.commit()
    _, out = run(db, "decide", lines, monkeypatch, capsys)
    assert out["tree"] == [["blog/x.md", B1, "head"]]
    # файл удалили, человек одобрил удаление
    _, out = run(db, "decide", ["D %s blog/x.md" % B1], monkeypatch, capsys)
    dele = db.scalar(select(RepoBlobApproval).where(RepoBlobApproval.blob_sha == ""))
    sb.decide_file(db, dele.id, "approve", user_id=uid, at=sb.now(), confirmed=True)
    db.commit()
    _, out = run(db, "decide", ["D %s blog/x.md" % B1], monkeypatch, capsys)
    assert out["tree"] == [] and out["held"] == []
    # ключ вернул тот же файл
    alerts_sent.clear()
    _, out = run(db, "decide", lines, monkeypatch, capsys)
    assert out["tree"] == [] and out["held"] == [["blog/x.md", "new", "", B1]] and out["new_pending"] == 1
    assert alerts_sent == [(1, 0)]
    again = db.scalar(select(RepoBlobApproval).where(RepoBlobApproval.base_sha == "", RepoBlobApproval.blob_sha == B1))
    assert again.state == "pending" and again.decided_at is None and again.decided_by is None
    assert [f["path"] for f in sb.pending_files(db)] == ["blog/x.md"]
    sb.decide_file(db, again.id, "approve", user_id=uid, at=sb.now(), confirmed=True)
    db.commit()
    _, out = run(db, "decide", lines, monkeypatch, capsys)
    assert out["tree"] == [["blog/x.md", B1, "head"]] and out["new_pending"] == 0


def test_pending_files_and_file_decision_rules(db, monkeypatch, capsys, alerts_sent):
    cid = blog_client(db)
    published(db, cid, "pervaya", B1)
    run(db, "decide", ["D %s blog/pervaya.md" % B1, "H %s blog/pervaya.md" % B2, "H %s blog/novaya.md" % B3],
        monkeypatch, capsys)
    assert alerts_sent == [(2, 0)]
    files = sb.pending_files(db)
    assert [(f["path"], f["kind"], f["base_sha"], f["blob_sha"]) for f in files] == [
        ("blog/novaya.md", "new", "", B3), ("blog/pervaya.md", "edit", B1, B2)]
    f = files[1]
    assert f["client_id"] == str(cid) and f["client_slug"] == "echo-ai" and f["repo"] == "o/echo-ai-blog"
    assert f["history_url"] == "https://github.com/o/echo-ai-blog/commits/main/blog/pervaya.md"
    assert sb.pending_count(db) == 2
    uid = make_user(db)
    rid = uuid.UUID(f["id"])
    for outcome, confirmed, code in (("maybe", True, "bad_outcome"), ("approve", False, "confirm_required")):
        with pytest.raises(sb.FileDecisionError) as e:
            sb.decide_file(db, rid, outcome, user_id=uid, at=sb.now(), confirmed=confirmed)
        assert e.value.code == code
    with pytest.raises(sb.FileDecisionError) as e:
        sb.decide_file(db, uuid.uuid4(), "reject", user_id=uid, at=sb.now())
    assert e.value.code == "not_found" and e.value.status == 404
    sb.decide_file(db, rid, "reject", user_id=uid, at=sb.now())   # отказ без подтверждения: файл просто держится
    db.commit()
    with pytest.raises(sb.FileDecisionError) as e:
        sb.decide_file(db, rid, "approve", user_id=uid, at=sb.now(), confirmed=True)
    assert e.value.code == "not_waiting"
    assert [x["path"] for x in sb.pending_files(db)] == ["blog/novaya.md"]
    # отклоненная правка держится и не возвращается в очередь
    alerts_sent.clear()
    _, out = run(db, "decide", ["D %s blog/pervaya.md" % B1, "H %s blog/pervaya.md" % B2], monkeypatch, capsys)
    assert out["tree"] == [["blog/pervaya.md", B1, "deployed"]] and out["new_pending"] == 0 and alerts_sent == [(0, 0)]


def test_file_decision_locks_row(db, monkeypatch, capsys, alerts_sent):
    """Н5 приемки «сломай» PR 1006: решение берет строку FOR UPDATE: второе решение того же файла ждет первое, а не
    читает «pending» и проходит проверки по устаревшему состоянию."""
    from sqlalchemy import text as sql
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session

    cid = blog_client(db)
    run(db, "decide", ["H %s blog/novaya.md" % B3], monkeypatch, capsys)
    rid = uuid.UUID(sb.pending_files(db)[0]["id"])
    uid = make_user(db)
    db.commit()
    sb.decide_file(db, rid, "reject", user_id=uid, at=sb.now())   # строка заблокирована до commit
    other = Session(bind=db.get_bind())
    try:
        other.execute(sql("SET lock_timeout = '300ms'"))
        with pytest.raises(OperationalError):
            # без блокировки чтение увидело бы pending и ответило бы confirm_required до записи
            sb.decide_file(other, rid, "approve", user_id=uid, at=sb.now(), confirmed=False)
    finally:
        other.rollback()
        other.close()
    db.commit()
    assert cid is not None


def test_history_url_only_for_plain_repo_and_blog_path():
    assert sb._history_url("o/echo-ai-blog", "blog/a.md") == "https://github.com/o/echo-ai-blog/commits/main/blog/a.md"
    for repo, path in (("", "blog/a.md"), ("o/r?x=1", "blog/a.md"), ("o/../r", "blog/a.md"), ("o/r", "README.md")):
        assert sb._history_url(repo, path) is None


def test_alert_text_has_numbers_only(monkeypatch):
    sent = []
    from echo_api import alerts
    monkeypatch.setattr(alerts, "send", lambda text: sent.append(text) or True)
    REAL_ALERT(0, 0)
    REAL_ALERT(3, 2)
    assert sent == ["Блог echo-ai.tech: 3 новых файлов ждут решения (админка, «Ждет решения»); еще 2 не записаны "
                    "из-за предела за круг"]
    monkeypatch.setattr(alerts, "send", lambda text: 1 / 0)
    REAL_ALERT(1, 0)   # сбой оповещения не ломает решение
