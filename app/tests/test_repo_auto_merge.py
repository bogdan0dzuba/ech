"""Автослияние PR статьи по согласию клиента (канал «репозиторий сайта», Issue #755, docs/SITE-REPO.md, раздел 4а).

Настоящий PostgreSQL, поддельный GitHub и страница сайта (как test_site_repo_publisher). Имен репозиториев клиентов
здесь нет (решение 83).
"""
from datetime import timedelta

import pytest
from fake_github import FakeGitHub
from sqlalchemy import select, text
from test_publisher import T0, imp, new_article
from test_site_repo_publisher import PATH, Env, row, setup_client

from echo_api import articles_routes, repo_access
from echo_api.database import session_factory
from echo_api.models import AuditLog, PublisherGuard, RepoAccess
from echo_api.publishing import content as c
from echo_api.publishing import publisher as P
from echo_api.publishing.github_repo import NO_RULES_PLAN, blob_sha


def consent(db, cid, version=None, at=T0 - timedelta(days=1)):
    """Согласие на автослияние; время включения по часам теста (по умолчанию задолго до PR: окно уже прошло)."""
    repo_access.set_auto_merge(db, cid, None, True, version or repo_access.AUTO_MERGE_VERSION)
    db.execute(text("UPDATE repo_access SET auto_merge_at = :at WHERE client_id = :c"), {"at": at, "c": cid})
    db.commit()


def opened(db, gh=None, on=True):
    cid, gh = setup_client(db, gh)
    if on:
        consent(db, cid)
    aid = new_article(db, cid)
    env = Env(db, gh)
    env.run()
    p = row(db, aid)
    assert p.status == "awaiting" and p.external_id == "1"
    return cid, aid, gh, env


def test_merges_own_pr_after_window_then_publishes(db):
    cid, aid, gh, env = opened(db)
    env.run(minutes=31)  # окно до слияния еще не прошло: владелец сайта может посмотреть и закрыть
    p = row(db, aid)
    assert p.last_reason == "auto_merge_wait" and gh.merges == []
    assert p.reconcile_after - env.clock() <= timedelta(minutes=30)  # следующая проверка к концу окна, не позже
    env.run(minutes=30)  # 61 минута от начала попытки: запас на время самой попытки (PR открыт внутри нее)
    assert gh.merges == [] and row(db, aid).last_reason == "auto_merge_wait"
    env.run(minutes=5)
    p = row(db, aid)
    assert p.status == "awaiting" and p.last_reason == "auto_merged" and not p.needs_human
    assert [(n, m) for n, m, _ in gh.merges] == [(1, "merge")]
    assert gh.merges[0][2]["sha"] == gh.branches["echo/kak-vybrat"]["head"]  # слито ровно прочитанное
    assert db.scalar(select(AuditLog).where(AuditLog.action == "publication_auto_merged")) is not None
    env.run(minutes=1)
    assert row(db, aid).last_reason == "merged_waiting_live"
    env.go_live()
    env.run(minutes=16)
    p = row(db, aid)
    assert p.status == "published" and p.last_reason == "published" and p.published_sha256 == p.attempt_sha256


def test_without_consent_nothing_is_merged(db):
    cid, aid, gh, env = opened(db, on=False)
    env.run(hours=3)
    assert row(db, aid).last_reason == "awaiting_merge" and gh.merges == []
    assert not any(c[0] == "PUT" and c[1].endswith("/merge") for c in gh.calls)


def test_consent_withdrawn_or_outdated_stops_merging(db, monkeypatch):
    cid, aid, gh, env = opened(db)
    repo_access.set_auto_merge(db, cid, None, False)  # выключил после открытия PR: адаптер этого запуска не знает
    env.run(hours=2)
    assert row(db, aid).last_reason == "awaiting_merge" and gh.merges == []
    consent(db, cid)
    monkeypatch.setattr(repo_access, "AUTO_MERGE_VERSION", "2099-01-01.1")  # текст согласия сменился
    env.run(minutes=31)
    assert gh.merges == []
    db.expire_all()
    assert repo_access.view(db.scalar(select(RepoAccess)), "active")["auto_merge_outdated"] is True


def test_pause_service_hold_and_restore_hold_block_merging(db):
    cid, aid, gh, env = opened(db)
    db.execute(text("UPDATE client SET publishing_paused_at = now() WHERE id = :c"), {"c": cid})
    db.commit()
    env.run(hours=2)
    assert gh.merges == [] and row(db, aid).status == "awaiting"
    db.execute(text("UPDATE client SET publishing_paused_at = NULL, status = 'closed' WHERE id = :c"), {"c": cid})
    db.commit()
    env.run(minutes=31)
    assert gh.merges == []
    db.execute(text("UPDATE client SET status = 'active' WHERE id = :c"), {"c": cid})
    db.commit()
    db.expire_all()
    guard = db.get(PublisherGuard, 1)
    assert guard is not None  # публикатор уже работал: строка опознания есть
    guard.hold_since, guard.hold_reason = env.clock(), "test"
    db.commit()
    env.run(minutes=31)
    assert gh.merges == []
    assert row(db, aid).status == "awaiting"  # проверка ожидающих идет и при запрете, слияния нет


def test_owner_edit_in_pr_is_left_to_owner(db):
    cid, aid, gh, env = opened(db)
    gh.owner_edit(1, PATH, b"---\ntitle: \"Svoe\"\n---\n\nText\n")
    env.run(hours=2)
    p = row(db, aid)
    assert p.last_reason == "auto_merge_edited" and p.merge_tries == P.MERGE_TRIES and not p.needs_human
    assert gh.merges == []
    env.run(hours=1)
    assert gh.merges == [] and row(db, aid).last_reason == "auto_merge_edited"  # причина остается видна


def test_copied_mark_with_other_content_is_not_merged(db):
    """Метку коммита владелец видит и может повторить в своем коммите: сливаем только наш blob файла статьи."""
    cid, aid, gh, env = opened(db)
    ours = gh.prs[1]["commits"][-1]["message"]
    gh.commit("echo/kak-vybrat", PATH, b"---\ntitle: \"Chuzhoe\"\n---\n\nText\n", ours)
    env.run(hours=2)
    assert gh.merges == [] and row(db, aid).last_reason == "auto_merge_edited"


def test_refusals_counted_then_human(db):
    cid, aid, gh, env = opened(db)
    gh.merge_refuse = 405  # правила ветки или обязательные проверки
    env.run(hours=1, minutes=6)
    p = row(db, aid)
    assert p.last_reason == "auto_merge_refused" and p.merge_tries == 1 and not p.needs_human
    env.run(minutes=31)
    assert row(db, aid).merge_tries == 2
    env.run(minutes=31)
    p = row(db, aid)
    assert p.last_reason == "auto_merge_failed" and p.merge_tries == 3 and p.needs_human
    assert any("автослиянии" in m for m in env.alerts)  # оповещение нам ушло
    puts = sum(1 for c in gh.calls if c[0] == "PUT" and c[1].endswith("/merge"))
    env.run(hours=2)
    assert sum(1 for c in gh.calls if c[0] == "PUT" and c[1].endswith("/merge")) == puts  # больше не пробуем
    p = row(db, aid)
    assert p.status == "awaiting" and p.last_reason == "auto_merge_failed"
    gh.merge(1)  # владелец слил сам
    env.go_live()
    env.run(minutes=31)
    assert row(db, aid).status == "published"


def test_forbidden_merge_does_not_break_access(db):
    cid, aid, gh, env = opened(db)
    gh.merge_refuse = 403
    env.run(hours=1, minutes=6)
    assert row(db, aid).last_reason == "auto_merge_refused"
    assert db.scalar(select(RepoAccess.status)) == "active"


def test_pending_mergeability_is_not_a_refusal_and_conflict_is(db):
    cid, aid, gh, env = opened(db)
    gh.mergeable = None
    env.run(hours=1, minutes=6)
    p = row(db, aid)
    assert p.merge_tries == 0 and p.last_reason == "awaiting_merge" and gh.merges == []
    gh.mergeable = False
    env.run(minutes=31)
    assert row(db, aid).merge_tries == 1 and gh.merges == []
    gh.mergeable = True
    env.run(minutes=31)
    assert len(gh.merges) == 1


def test_squash_only_repository_keeps_mark_in_history(db):
    gh = FakeGitHub()
    gh.repo_flags = {"allow_merge_commit": False, "allow_squash_merge": True}
    cid, aid, gh, env = opened(db, gh)
    mark = gh.prs[1]["commits"][-1]["message"].strip().splitlines()[-1]
    env.run(hours=1, minutes=6)
    (n, method, body), = gh.merges
    assert method == "squash" and mark in body["commit_message"].splitlines()
    assert blob_sha(gh.branches["main"]["files"][PATH]) == row(db, aid).repo_blob_sha


def test_no_merge_method_is_refusal(db):
    gh = FakeGitHub()
    gh.repo_flags = {"allow_merge_commit": False, "allow_squash_merge": False, "allow_rebase_merge": False}
    cid, aid, gh, env = opened(db, gh)
    env.run(hours=1, minutes=6)
    assert row(db, aid).merge_tries == 1 and gh.merges == []


def test_sha_changed_between_read_and_merge_is_refusal(db):
    cid, aid, gh, env = opened(db)
    gh.fail.append(("PUT", r"/pulls/1/merge$", 409))
    env.run(hours=1, minutes=6)
    p = row(db, aid)
    assert p.last_reason == "auto_merge_refused" and p.merge_tries == 1


def test_waiting_rows_count_toward_open_pr_limit(db):
    assert set(P.AUTO_MERGE_REASONS) <= set(P.OPEN_REASONS)


# ---------- приемка «сломай» PR 784: С1-С3, Н1-Н4 ----------

def puts(gh):
    return sum(1 for c in gh.calls if c[0] == "PUT" and c[1].endswith("/merge"))


def test_protected_default_branch_is_never_merged(db):
    """С1: ключ администратора сливает через API в обход защиты ветки: при защите или правилах не сливаем вовсе."""
    gh = FakeGitHub()
    gh.protected = True
    cid, aid, gh, env = opened(db, gh)
    env.run(hours=1, minutes=6)
    p = row(db, aid)
    assert p.last_reason == "auto_merge_protected" and p.merge_tries == P.MERGE_TRIES and not p.needs_human
    env.run(hours=2)
    assert puts(gh) == 0 and row(db, aid).last_reason == "auto_merge_protected"
    db.expire_all()
    assert articles_routes._pr_merged("auto_merge_protected") is False  # кабинет: PR открыт, ждет владельца


def test_ruleset_requiring_review_blocks_but_harmless_rules_do_not(db):
    gh = FakeGitHub()
    gh.rules = [{"type": "deletion"}, {"type": "pull_request", "parameters": {"required_approving_review_count": 1}}]
    cid, aid, gh, env = opened(db, gh)
    env.run(hours=1, minutes=6)
    assert row(db, aid).last_reason == "auto_merge_protected" and puts(gh) == 0
    gh2 = FakeGitHub()
    gh2.rules = [{"type": "deletion"}, {"type": "non_fast_forward"}]
    db.execute(text("TRUNCATE client CASCADE"))
    db.commit()
    cid, aid, gh2, env = opened(db, gh2)
    env.run(hours=1, minutes=6)
    assert len(gh2.merges) == 1


def give_consent(db, cid, version):
    """Согласие с этой версией текста, дано давно (прежний текст нынешний код уже не принимает)."""
    consent(db, cid)
    db.execute(text("UPDATE repo_access SET auto_merge_version = :v"), {"v": version})
    db.commit()


@pytest.mark.parametrize("version, merged", [(repo_access.AUTO_MERGE_VERSION, True), ("2026-12-16.2", False)])
def test_protection_github_does_not_enforce(db, version, merged):
    """Закрытый репозиторий на бесплатном тарифе (Issue #1591): статью сливаем только при согласии с новым текстом,
    прежний обещал при настроенной защите не сливать вовсе и остается в силе."""
    cid, aid, gh, env = opened(db, on=False)
    give_consent(db, cid, version)
    gh.branch_json = {"name": "main", "protected": False, "protection": {"enabled": True}}
    gh.rules_refuse = (403, {"message": NO_RULES_PLAN, "status": "403"})
    env.run(hours=1, minutes=6)
    assert (len(gh.merges), row(db, aid).last_reason) == ((1, "auto_merged") if merged else (0, "auto_merge_protected"))


def test_earlier_consent_still_merges_without_protection(db):
    cid, aid, gh, env = opened(db, on=False)
    give_consent(db, cid, "2026-12-16.2")
    env.run(hours=1, minutes=6)
    assert len(gh.merges) == 1
    assert repo_access.view(db.scalar(select(RepoAccess)), "active")["auto_merge_outdated"] is False


@pytest.mark.parametrize("method, version", [("token", "2026-12-16.2"), ("app", "2026-12-18.1")])
def test_earlier_text_cannot_be_agreed_to_again(db, method, version):
    """Прежний текст в силе только у тех, кто согласился раньше: включить с ним заново нельзя, иначе в строку записалась
    бы нынешняя версия, которую человек не читал."""
    cid, _ = setup_client(db)
    if method == "app":
        db.execute(text("UPDATE repo_access SET method = 'app', installation_id = 1, repository_id = 1, "
                        "token_enc = NULL, token_last4 = NULL"))
    db.commit()
    with pytest.raises(repo_access.ConnectError, match="consent_outdated"):
        repo_access.set_auto_merge(db, cid, None, True, version)
    assert db.scalar(select(RepoAccess.auto_merge_at)) is None


def test_unreadable_protection_counts_as_protected(db):
    cid, aid, gh, env = opened(db)
    gh.fail.append(("GET", r"/rules/branches/", 403))
    env.run(hours=1, minutes=6)
    assert row(db, aid).last_reason == "auto_merge_protected" and gh.merges == []
    assert db.scalar(select(RepoAccess.status)) == "active"  # доступ к остальному не ломаем


def test_github_outage_on_protection_read_is_retried(db):
    cid, aid, gh, env = opened(db)
    gh.fail.append(("GET", r"/branches/main$", 502))
    env.run(hours=1, minutes=6)
    p = row(db, aid)
    assert p.merge_tries == 0 and gh.merges == []
    gh.fail.clear()
    env.run(minutes=31)
    assert len(gh.merges) == 1


def test_only_clean_mergeable_state_is_merged(db):
    """С1: blocked (обязательные проверки, одобрение), behind, unstable: отказ со счетом; unknown: ждем без счета."""
    cid, aid, gh, env = opened(db)
    gh.mergeable_state = "unknown"
    env.run(hours=1, minutes=6)
    assert row(db, aid).merge_tries == 0 and puts(gh) == 0
    for n, state in enumerate(("blocked", "behind"), 1):
        gh.mergeable_state = state
        env.run(minutes=31)
        p = row(db, aid)
        assert p.merge_tries == n and p.last_reason == "auto_merge_refused" and puts(gh) == 0
    gh.mergeable_state = "unstable"
    env.run(minutes=31)
    p = row(db, aid)
    assert p.last_reason == "auto_merge_failed" and p.needs_human and puts(gh) == 0


def test_dirty_state_is_conflict(db):
    cid, aid, gh, env = opened(db)
    gh.mergeable_state = "dirty"
    env.run(hours=1, minutes=6)
    assert row(db, aid).merge_tries == 1 and puts(gh) == 0


def test_withdrawn_article_is_not_merged(db):
    """С2: статью сняли в main (status: draft), пока PR открыт: снятие отказывает, но автослияние останавливается."""
    cid, aid, gh, env = opened(db)
    r = c.withdraw_article(db, cid, "kak-vybrat", now=env.clock())
    db.commit()
    assert r.status == "refused" and r.reason == "draft_article_awaiting"
    p = row(db, aid)
    assert p.merge_tries == c.MERGE_STOPPED and p.last_reason == "auto_merge_stopped"
    assert db.scalar(select(AuditLog).where(AuditLog.action == "auto_merge_stopped")) is not None
    env.run(hours=2)
    assert puts(gh) == 0 and row(db, aid).last_reason == "auto_merge_stopped"
    assert articles_routes._pr_merged("auto_merge_stopped") is False


def test_changed_article_in_main_stops_merging(db):
    cid, aid, gh, env = opened(db)
    r = imp(db, cid, body="v2", now=env.clock())
    assert r.status == "refused"
    env.run(hours=2)
    assert puts(gh) == 0 and row(db, aid).last_reason == "auto_merge_stopped"


def test_article_that_is_no_longer_the_approved_one_is_not_merged(db):
    """Последняя сверка перед выпуском: текст в базе уже не тот, что согласован, а остановку никто не поставил."""
    cid, aid, gh, env = opened(db)
    db.execute(text("UPDATE article SET approved_sha256 = :h WHERE id = :a"), {"h": "0" * 64, "a": aid})
    db.commit()
    env.run(hours=2)
    assert puts(gh) == 0 and row(db, aid).status == "awaiting"
    db.execute(text("UPDATE article SET approved_sha256 = content_sha256 WHERE id = :a"), {"a": aid})
    db.commit()
    env.run(hours=2)
    assert puts(gh) == 1  # держала именно сверка


def test_stop_between_check_and_merge_is_honoured(db, monkeypatch):
    """С2 и Н1: строку перечитываем перед самим PUT: снятие во время проверок PR тоже останавливает слияние."""
    cid, aid, gh, env = opened(db)

    def hook(method, path):
        if method == "GET" and path.endswith("/pulls/1/files"):
            with session_factory()() as s:
                c.withdraw_article(s, cid, "kak-vybrat", now=env.clock())
                s.commit()

    gh.on_request = hook
    env.run(hours=1, minutes=6)
    assert puts(gh) == 0 and row(db, aid).merge_tries == c.MERGE_STOPPED


def test_consent_switched_off_during_checks_is_honoured(db):
    cid, aid, gh, env = opened(db)

    def hook(method, path):
        if method == "GET" and path.endswith("/pulls/1/files"):
            with session_factory()() as s:
                repo_access.set_auto_merge(s, cid, None, False)
                s.commit()

    gh.on_request = hook
    env.run(hours=1, minutes=6)
    assert puts(gh) == 0 and row(db, aid).merge_tries == 0


def test_new_round_resets_merge_tries(db):
    """С3: правка владельца остановила раунд, владелец закрыл PR, повтор человеком: новый PR снова сливается."""
    cid, aid, gh, env = opened(db)
    gh.owner_edit(1, PATH, b"---\ntitle: \"Svoe\"\n---\n\nText\n")
    env.run(hours=1, minutes=6)
    assert row(db, aid).merge_tries == P.MERGE_TRIES
    gh.close(1)
    env.run(minutes=31)
    p = row(db, aid)
    assert p.status == "failed" and p.last_reason == "pr_closed_unmerged"
    assert c.retry_failed(db, cid, p.id, user_id=None, role="client", now=env.clock())
    db.commit()
    assert row(db, aid).merge_tries == 0
    env.run(minutes=1)
    p = row(db, aid)
    assert p.status == "awaiting" and p.external_id == "2" and p.merge_tries == 0
    env.run(hours=1, minutes=6)
    assert [n for n, _, _ in gh.merges] == [2] and row(db, aid).last_reason == "auto_merged"


def test_window_also_counts_from_enabling_consent(db):
    """Н2: PR открыт давно, согласие включили сейчас: сливаем через час после включения, а не на ближайшей проверке."""
    cid, aid, gh, env = opened(db, on=False)
    env.run(hours=3)
    consent(db, cid, at=env.clock())
    env.run(minutes=31)
    p = row(db, aid)
    assert puts(gh) == 0 and p.last_reason == "auto_merge_wait"
    assert p.reconcile_after - env.clock() <= timedelta(minutes=34)  # к концу окна от включения
    env.run(minutes=35)
    assert len(gh.merges) == 1


def test_row_waiting_for_human_is_not_merged(db):
    """Н3: строка ждет решения человека (после восстановления базы, 7 суток): автослияние ее не трогает."""
    cid, aid, gh, env = opened(db)
    db.execute(text("UPDATE publication SET needs_human = true, last_reason = 'restore_awaiting' "
                    "WHERE article_id = :a"), {"a": aid})
    db.commit()
    env.run(hours=2)
    assert puts(gh) == 0


def test_pr_older_than_14_days_is_stopped_not_merged(db):
    """Н4: PR старше 14 суток останавливается (failed), а не сливается."""
    cid, aid, gh, env = opened(db)
    db.execute(text("UPDATE publication SET attempt_started_at = attempt_started_at - interval '15 days' "
                    "WHERE article_id = :a"), {"a": aid})
    db.commit()
    env.run(minutes=31)
    p = row(db, aid)
    assert p.status == "failed" and p.last_reason == "pr_open_14d" and puts(gh) == 0


# ---------- приемка «сломай» дельты d953452: С4 ----------

def test_withdrawn_while_unknown_stays_stopped_after_automatic_retry(db):
    """С4: снятие при unknown, затем сверка «не найдено» и автоповтор без человека: PR откроется с прежним текстом,
    но автослияние остается остановленным (захват обнуляет только счет отказов)."""
    cid, gh = setup_client(db)
    consent(db, cid)
    aid = new_article(db, cid)
    gh.fail.append(("POST", r"/pulls$", 502))
    env = Env(db, gh)
    env.run()
    assert row(db, aid).status == "unknown" and not gh.prs
    r = c.withdraw_article(db, cid, "kak-vybrat", now=env.clock())
    db.commit()
    assert r.reason == "draft_article_unknown" and row(db, aid).merge_tries == c.MERGE_STOPPED
    gh.fail.clear()
    env.run(minutes=11)
    env.run(minutes=11)
    p = row(db, aid)
    assert p.status == "awaiting" and p.external_id == "1" and p.merge_tries == c.MERGE_STOPPED
    env.run(hours=3)
    assert puts(gh) == 0 and row(db, aid).last_reason == "auto_merge_stopped"


def test_withdrawn_while_publishing_stays_stopped_after_new_claim(db):
    """С4: снятие во время попытки (publishing) и новый захват той же строки (как после NotSent): остановка остается."""
    cid, gh = setup_client(db)
    consent(db, cid)
    aid = new_article(db, cid)
    env = Env(db, gh)
    seen = []

    def hook(method, path):
        if method == "POST" and path.endswith("/pulls") and not seen:
            seen.append(1)
            with session_factory()() as s:
                assert c.withdraw_article(s, cid, "kak-vybrat", now=env.clock()).reason == "draft_article_publishing"
                s.commit()

    gh.on_request = hook
    env.run()
    p = row(db, aid)
    assert p.status == "awaiting" and p.merge_tries == c.MERGE_STOPPED
    env.run(hours=2)
    assert puts(gh) == 0 and row(db, aid).last_reason == "auto_merge_stopped"
    db.execute(text("UPDATE publication SET status = 'pending', attempt_id = NULL, external_id = NULL "
                    "WHERE article_id = :a"), {"a": aid})
    db.commit()
    gh.close(1)
    env.run(minutes=1)  # новый захват без человека
    p = row(db, aid)
    assert p.merge_tries == c.MERGE_STOPPED
    env.run(hours=3)
    assert puts(gh) == 0


def test_human_retry_keeps_stop_but_new_import_clears_it(db):
    """Повтор человеком остановку не снимает (в main статья снята); новый принятый импорт снимает."""
    cid, aid, gh, env = opened(db)
    c.withdraw_article(db, cid, "kak-vybrat", now=env.clock())
    db.commit()
    gh.close(1)
    env.run(minutes=31)
    p = row(db, aid)
    assert p.status == "failed"
    assert c.retry_failed(db, cid, p.id, user_id=None, role="client", now=env.clock())
    db.commit()
    assert row(db, aid).merge_tries == c.MERGE_STOPPED
    db.execute(text("UPDATE publication SET status = 'failed' WHERE article_id = :a"), {"a": aid})
    db.commit()
    r = imp(db, cid, body="v2", now=env.clock())  # новый текст в main (публикация не начата)
    assert r.status == "updated"
    assert row(db, aid).merge_tries == 0


def test_stop_during_refused_merge_is_not_overwritten(db):
    """С5: импорт остановил автослияние, пока публикатор сливал, GitHub отказал: счет отказов не затирает остановку."""
    cid, aid, gh, env = opened(db)
    gh.merge_refuse = 405

    def hook(method, path):
        if method == "PUT" and path.endswith("/pulls/1/merge"):
            with session_factory()() as s:
                c.withdraw_article(s, cid, "kak-vybrat", now=env.clock())
                s.commit()

    gh.on_request = hook
    env.run(hours=1, minutes=6)
    gh.on_request, gh.merge_refuse = None, None
    p = row(db, aid)
    assert p.merge_tries == c.MERGE_STOPPED and p.last_reason == "auto_merge_stopped" and not p.needs_human
    env.run(minutes=31)
    env.run(hours=2)
    assert gh.merges == [] and row(db, aid).last_reason == "auto_merge_stopped"
