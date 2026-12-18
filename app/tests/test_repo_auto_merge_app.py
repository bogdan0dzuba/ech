"""Автослияние при доступе через приложение GitHub и правилах ветки, которые приложение не обходит (решение DECNUM,
часть 3в решения 895, docs/SITE-REPO-ISOLATION.md, раздел 4). Без базы: адаптер на поддельном GitHub.
Номера наборов и репозиториев условные, имен репозиториев клиентов нет (решение 83)."""
import pytest
from fake_github import REPO, TOKEN, FakeGitHub
from test_site_repo_adapter import Live, fmt, item

from echo_api.publishing.github_repo import GitHubClient, RepoChannel

CHECKS = {"type": "required_status_checks", "ruleset_id": 11,
          "parameters": {"required_status_checks": [{"context": "build"}],
                         "strict_required_status_checks_policy": False}}
PR0 = {"type": "pull_request", "ruleset_id": 11,
       "parameters": {"required_approving_review_count": 0, "require_code_owner_review": False,
                      "require_last_push_approval": False, "dismiss_stale_reviews_on_push": False,
                      "required_review_thread_resolution": False}}


def channel(gh, app_rules=True):
    client = GitHubClient(TOKEN, REPO, transport=gh.transport())
    return RepoChannel(client, fmt(), marker_secret=b"s" * 32, live_check=Live(), auto_merge=True,
                       app_rules=app_rules)


def opened(gh, app_rules=True):
    ch = channel(gh, app_rules)
    it = item()
    res = ch.publish(it)
    return ch, it, res.revision


def rulesets_read(gh):
    return [p for m, p in gh.calls if m == "GET" and "/rulesets/" in p]


def test_app_merges_under_rules_it_cannot_bypass():
    gh = FakeGitHub()
    gh.rules = [{"type": "deletion", "ruleset_id": 10}, CHECKS, PR0]
    gh.rulesets = {11: "never"}
    ch, it, blob = opened(gh)
    res = ch.merge(it, "1", blob)
    assert res.merged and len(gh.merges) == 1
    assert len(rulesets_read(gh)) == 1  # набор читается один раз, набор с безвредным правилом не читается


def test_checks_not_passed_are_refused_by_state_not_merged():
    """GitHub применяет правила к приложению: пока проверки не прошли, PR blocked, это отказ со счетом, не слияние."""
    gh = FakeGitHub()
    gh.rules = [CHECKS]
    gh.rulesets = {11: "never"}
    ch, it, blob = opened(gh)
    gh.mergeable_state = "blocked"
    res = ch.merge(it, "1", blob)
    assert not res.merged and res.code == "refused" and gh.merges == []


@pytest.mark.parametrize("bypass", ["always", "pull_requests_only", "exempt", None, "NEVER"])
def test_app_that_can_bypass_or_unknown_answer_is_protected(bypass):
    gh = FakeGitHub()
    gh.rules = [CHECKS]
    gh.rulesets = {11: bypass}
    ch, it, blob = opened(gh)
    res = ch.merge(it, "1", blob)
    assert res.code == "protected" and gh.merges == []


@pytest.mark.parametrize("rule", [
    {**PR0, "parameters": {**PR0["parameters"], "required_approving_review_count": 1}},
    {**PR0, "parameters": {**PR0["parameters"], "require_code_owner_review": True}},
    {**PR0, "parameters": {**PR0["parameters"], "require_last_push_approval": True}},
    {**PR0, "parameters": {k: v for k, v in PR0["parameters"].items() if k != "required_approving_review_count"}},
    {**PR0, "parameters": {**PR0["parameters"], "required_approving_review_count": False}},
    {**PR0, "parameters": None},
    {"type": "required_signatures", "ruleset_id": 11},
    {"type": "update", "ruleset_id": 11},
    {"type": "required_linear_history", "ruleset_id": 11},
    {"type": "brand_new_rule", "ruleset_id": 11},
    {"type": "required_status_checks"},  # без номера набора
    {"type": "required_status_checks", "ruleset_id": True},
    {"type": "required_status_checks", "ruleset_id": "11"},
    "required_status_checks",
])
def test_other_rules_stay_protected_without_reading_rulesets(rule):
    gh = FakeGitHub()
    gh.rules = [rule]
    gh.rulesets = {11: "never"}
    ch, it, blob = opened(gh)
    res = ch.merge(it, "1", blob)
    assert res.code == "protected" and gh.merges == [] and rulesets_read(gh) == []


def test_classic_protection_stays_protected_for_app():
    gh = FakeGitHub()
    gh.protected = True
    gh.rules = [CHECKS]
    gh.rulesets = {11: "never"}
    ch, it, blob = opened(gh)
    assert ch.merge(it, "1", blob).code == "protected" and gh.merges == []


def test_token_access_keeps_old_rule():
    """Ключ клиента (администратор) обходит правила через API: у него по-прежнему мешает любое правило."""
    gh = FakeGitHub()
    gh.rules = [CHECKS]
    gh.rulesets = {11: "never"}
    ch, it, blob = opened(gh, app_rules=False)
    assert ch.merge(it, "1", blob).code == "protected" and rulesets_read(gh) == []


def test_ruleset_unreadable_or_one_of_many_bypassable_is_protected():
    gh = FakeGitHub()
    gh.rules = [CHECKS, {**PR0, "ruleset_id": 12}]
    gh.rulesets = {11: "never"}  # 12 не читается (404)
    ch, it, blob = opened(gh)
    assert ch.merge(it, "1", blob).code == "protected"
    gh.rulesets = {11: "never", 12: "always"}
    assert ch.merge(it, "1", blob).code == "protected"
    gh.rulesets = {11: "never", 12: "never"}
    assert ch.merge(it, "1", blob).merged


def test_too_many_rulesets_is_protected_without_reading():
    gh = FakeGitHub()
    gh.rules = [{**CHECKS, "ruleset_id": n} for n in range(1, RepoChannel.MAX_RULESETS + 2)]
    gh.rulesets = {n: "never" for n in range(1, RepoChannel.MAX_RULESETS + 2)}
    ch, it, blob = opened(gh)
    assert ch.merge(it, "1", blob).code == "protected" and rulesets_read(gh) == []


def test_ruleset_outage_is_retried_not_protected():
    from echo_api.publishing.github_repo import ReconcileError

    gh = FakeGitHub()
    gh.rules = [CHECKS]
    gh.rulesets = {11: "never"}
    ch, it, blob = opened(gh)
    gh.fail.append(("GET", r"/rulesets/11$", 502))
    with pytest.raises(ReconcileError):
        ch.merge(it, "1", blob)
    gh.fail.clear()
    assert ch.merge(it, "1", blob).merged


def test_harmless_rules_only_need_no_ruleset_read():
    gh = FakeGitHub()
    gh.rules = [{"type": "deletion", "ruleset_id": 3}, {"type": "non_fast_forward", "ruleset_id": 3}]
    ch, it, blob = opened(gh)
    assert ch.merge(it, "1", blob).merged and rulesets_read(gh) == []


class DB:
    def get_bind(self):
        return None


def test_live_source_passes_app_rules_only_for_app(monkeypatch):
    """Канал строится с app_rules только для доступа через приложение (installation_id в Loaded)."""
    from echo_api import repo_access
    from echo_api.publishing import live

    built = []

    class Spy(RepoChannel):
        def __init__(self, *a, **kw):
            built.append(kw.get("app_rules"))
            super().__init__(*a, **kw)

    monkeypatch.setattr(live, "RepoChannel", Spy)
    for iid, want in ((None, False), (77, True)):
        loaded = repo_access.Loaded(TOKEN, REPO, fmt(), auto_merge=True, installation_id=iid)
        monkeypatch.setattr(repo_access, "load", lambda db, cid, _l=loaded: _l)
        src = live.LiveSource(b"s" * 32, github_transport=FakeGitHub().transport(), live_check=Live())
        assert src._repo(DB(), 1) is not None
        assert built[-1] is want
