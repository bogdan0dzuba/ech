"""Автослияние при доступе через приложение GitHub и правилах ветки, которые приложение не обходит (решение 1024,
часть 3в решения 895, docs/SITE-REPO-ISOLATION.md, раздел 4). Без базы: адаптер на поддельном GitHub.
Номера наборов и репозиториев условные, имен репозиториев клиентов нет (решение 83)."""
import pytest
from fake_github import REPO, TOKEN, FakeGitHub
from test_site_repo_adapter import Live, fmt, item

from echo_api.publishing.github_repo import GitHubClient, RepoChannel, blob_sha
from echo_api.publishing.page_repo import PageRepo

CHECKS = {"type": "required_status_checks", "ruleset_id": 11,
          "parameters": {"required_status_checks": [{"context": "build"}],
                         "strict_required_status_checks_policy": False}}
PR0 = {"type": "pull_request", "ruleset_id": 11,
       "parameters": {"required_approving_review_count": 0, "require_code_owner_review": False,
                      "require_last_push_approval": False, "dismiss_stale_reviews_on_push": False,
                      "required_review_thread_resolution": False}}


def channel(gh, app_rules=True, unenforced=False):
    client = GitHubClient(TOKEN, REPO, transport=gh.transport())
    return RepoChannel(client, fmt(), marker_secret=b"s" * 32, live_check=Live(), auto_merge=True,
                       app_rules=app_rules, trust_no_rules_plan=unenforced)


def opened(gh, app_rules=True, unenforced=False):
    ch = channel(gh, app_rules, unenforced)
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
    {**PR0, "parameters": {**PR0["parameters"], "required_reviewers": [{"file_patterns": ["*"], "minimum_approvals": 1,
                                                                         "reviewer": {"id": 5, "type": "Team"}}]}},
    {**PR0, "parameters": {**PR0["parameters"], "require_extra_approval_for_unattributed_changes": True}},
    {**PR0, "parameters": {**PR0["parameters"], "brand_new_param": False}},
    {**PR0, "parameters": {**PR0["parameters"], "allowed_merge_methods": ["merge", "fast_forward"]}},
    {**PR0, "parameters": {**PR0["parameters"], "allowed_merge_methods": []}},
    {**CHECKS, "parameters": None},
    {**CHECKS, "parameters": {**CHECKS["parameters"], "brand_new_param": 1}},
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
            built.append((kw.get("app_rules"), kw.get("trust_no_rules_plan")))
            super().__init__(*a, **kw)

    monkeypatch.setattr(live, "RepoChannel", Spy)
    for iid, new, want in ((None, False, (False, False)), (77, False, (True, False)), (77, True, (True, True))):
        loaded = repo_access.Loaded(TOKEN, REPO, fmt(), auto_merge=True, merge_unenforced=new, installation_id=iid)
        monkeypatch.setattr(repo_access, "load", lambda db, cid, _l=loaded: _l)
        src = live.LiveSource(b"s" * 32, github_transport=FakeGitHub().transport(), live_check=Live())
        assert src._repo(DB(), 1) is not None
        assert built[-1] == want


# ---------- приемка «документы» PR 1024: Д1, Д2 ----------

# ответ настоящего GitHub (GET branches/main и rules/branches/main публичного репозитория продукта, 18.12.2026, только
# чтение): ветка только с набором правил отдает protected true, классическую защиту отличает protection.enabled;
# require_extra_approval_for_unattributed_changes там true, здесь false (true проверяет следующий тест)
REAL_BRANCH = {"name": "main", "protected": True,
               "protection": {"enabled": False, "required_status_checks": {"checks": [], "contexts": [],
                                                                           "enforcement_level": "off"}}}
REAL_RULES = [
    {"parameters": None, "ruleset_id": 29195878, "type": "deletion"},
    {"parameters": None, "ruleset_id": 29195878, "type": "non_fast_forward"},
    {"parameters": {"allowed_merge_methods": ["merge", "squash", "rebase"], "dismiss_stale_reviews_on_push": False,
                    "require_code_owner_review": False, "require_extra_approval_for_unattributed_changes": False,
                    "require_last_push_approval": False, "required_approving_review_count": 0,
                    "required_review_thread_resolution": True, "required_reviewers": []},
     "ruleset_id": 29195878, "type": "pull_request"},
    {"parameters": {"do_not_enforce_on_create": False, "required_status_checks": [{"context": "backend",
                                                                                   "integration_id": 15368}],
                    "strict_required_status_checks_policy": False},
     "ruleset_id": 29195878, "type": "required_status_checks"},
]


def real_shape(gh, branch=REAL_BRANCH):
    gh.branch_json = branch


def test_real_github_shape_rules_only_branch_is_merged():
    """Д1: на настоящем GitHub ветка только с наборами отдает protected true и protection.enabled false."""
    gh = FakeGitHub()
    gh.rules = REAL_RULES
    gh.rulesets = {29195878: "never"}
    ch, it, blob = opened(gh)
    real_shape(gh)
    res = ch.merge(it, "1", blob)
    assert res.merged and len(rulesets_read(gh)) == 1


@pytest.mark.parametrize("branch", [
    {**REAL_BRANCH, "protection": {**REAL_BRANCH["protection"], "enabled": True}},  # классическая защита
    {"name": "main", "protected": True},  # нет поля protection
    {**REAL_BRANCH, "protection": {"enabled": None}},
    {**REAL_BRANCH, "protection": "off"},
])
def test_classic_or_unclear_protection_stays_protected(branch):
    gh = FakeGitHub()
    gh.rules = REAL_RULES
    gh.rulesets = {29195878: "never"}
    ch, it, blob = opened(gh)
    real_shape(gh, branch)
    assert ch.merge(it, "1", blob).code == "protected" and rulesets_read(gh) == [] and gh.merges == []


def test_extra_approval_in_real_ruleset_is_protected():
    """Д2: в наборе продукта require_extra_approval_for_unattributed_changes true: одобрение возможно, не сливаем."""
    gh = FakeGitHub()
    rules = [dict(r) for r in REAL_RULES]
    rules[2] = {**rules[2], "parameters": {**rules[2]["parameters"],
                                           "require_extra_approval_for_unattributed_changes": True}}
    gh.rules = rules
    gh.rulesets = {29195878: "never"}
    ch, it, blob = opened(gh)
    assert ch.merge(it, "1", blob).code == "protected"


def test_allowed_merge_methods_narrow_the_method():
    gh = FakeGitHub()
    gh.rules = [{**PR0, "parameters": {**PR0["parameters"], "allowed_merge_methods": ["squash", "rebase"]}},
                {**CHECKS, "ruleset_id": 12}]
    gh.rulesets = {11: "never", 12: "never"}
    ch, it, blob = opened(gh)
    assert ch.merge(it, "1", blob).merged and gh.merges[0][1] == "squash"


def test_token_access_with_harmless_ruleset_only_is_merged():
    """784: безвредные правила наборов не мешают и ключу клиента (раньше protected true их останавливал)."""
    gh = FakeGitHub()
    gh.rules = REAL_RULES[:2]
    ch, it, blob = opened(gh, app_rules=False)
    assert ch.merge(it, "1", blob).merged


# ---------- приемка «сломай» PR 1024: С1 ----------

def test_bypassable_ruleset_on_second_page_is_not_skipped():
    """С1: правила постраничные; полная страница или ссылка на следующую: прочитано не все, защита."""
    rules = []
    for n in range(1, 11):  # 10 наборов по 10 правил = 100 правил, набор с обходом 101-м
        rules += [{"type": "deletion", "ruleset_id": n}] * 7 + [{**CHECKS, "ruleset_id": n}, {**PR0, "ruleset_id": n},
                                                                  {"type": "creation", "ruleset_id": n}]
    gh = FakeGitHub()
    gh.rules = rules + [{**CHECKS, "ruleset_id": 99}]
    gh.rulesets = {**{n: "never" for n in range(1, 11)}, 99: "always"}
    ch, it, blob = opened(gh)
    assert ch.merge(it, "1", blob).code == "protected" and gh.merges == [] and rulesets_read(gh) == []
    assert any(p.endswith("/rules/branches/main") for m, p in gh.calls)


@pytest.mark.parametrize("count,merged", [(31, True), (99, True), (100, False)])
def test_full_rules_page_means_protected(count, merged):
    gh = FakeGitHub()
    gh.rules = [{"type": "deletion", "ruleset_id": 3}] * count
    ch, it, blob = opened(gh, app_rules=False)
    res = ch.merge(it, "1", blob)
    assert res.merged is merged and (merged or res.code == "protected")


# ---------- закрытый репозиторий на бесплатном тарифе (docs/SITE-REPO.md, раздел 4а) ----------

# ответы настоящего GitHub (24.12.2026, только чтение): наборов правил на этом тарифе нет, при protected false поле
# protection.enabled при этом true
FREE_BRANCH = {"name": "main", "protected": False,
               "protection": {"enabled": True, "required_status_checks": {"checks": [], "contexts": [],
                                                                          "enforcement_level": "off"}}}
FREE_TEXT = "Upgrade to GitHub Pro or make this repository public to enable this feature."
FREE_RULES = {"message": FREE_TEXT, "status": "403",
              "documentation_url": "https://docs.github.com/rest/repos/rules#get-rules-for-a-branch"}


def free_plan(branch=FREE_BRANCH, status=403, body=FREE_RULES):
    gh = FakeGitHub()
    gh.branch_json = branch
    gh.rules_refuse = (status, body)
    return gh


def edited(gh, app_rules=True):
    """Согласованная правка вышедшей страницы: путь page_edit (PageRepo). Возвращает итог слияния."""
    old, new = b"---\ntitle: a\n---\nold\n", b"---\ntitle: a\n---\nnew\n"
    path = fmt().path("page")
    gh.branches["main"]["files"][path] = old
    repo = PageRepo(GitHubClient(TOKEN, REPO, transport=gh.transport()), fmt(), app_rules=app_rules)
    number, _ = repo.propose(mark="a" * 32, path=path, before_blob=blob_sha(old), data=new, title="x", body="x")
    return repo.merge_edit(number, mark="a" * 32, path=path, before_blob=blob_sha(old), after_blob=blob_sha(new),
                           title="x", allowed=lambda: True)


@pytest.mark.parametrize("app_rules", [True, False])
def test_page_edit_in_private_repo_on_free_plan_is_merged(app_rules):
    gh = free_plan()
    assert edited(gh, app_rules).merged and len(gh.merges) == 1


def test_free_plan_still_needs_clean_state():
    gh = free_plan()
    gh.mergeable_state = "unstable"
    assert edited(gh).code == "refused" and gh.merges == []


@pytest.mark.parametrize("app_rules", [True, False])
@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("unenforced", [True, False])
def test_article_on_free_plan_follows_the_consent(app_rules, enabled, unenforced):
    """Прежнее согласие обещает не сливать ветку с настроенной защитой вовсе, даже недействующей; новое (Issue #1591)
    говорит, что такую защиту препятствием не считаем."""
    gh = free_plan(branch={**FREE_BRANCH, "protection": {"enabled": enabled}})
    ch, it, blob = opened(gh, app_rules, unenforced)
    res = ch.merge(it, "1", blob)
    assert (res.merged, len(gh.merges)) == (unenforced, int(unenforced)) and (unenforced or res.code == "protected")


@pytest.mark.parametrize("branch, body", [
    ({**FREE_BRANCH, "protected": True}, FREE_RULES),
    (FREE_BRANCH, {**FREE_RULES, "message": "Resource not accessible by integration"}),
])
def test_article_with_new_consent_still_stops_at_real_protection(branch, body):
    gh = free_plan(branch=branch, body=body)
    ch, it, blob = opened(gh, unenforced=True)
    assert ch.merge(it, "1", blob).code == "protected" and gh.merges == []


@pytest.mark.parametrize("status,body", [
    (403, {**FREE_RULES, "message": "Resource not accessible by integration"}),
    (403, {**FREE_RULES, "message": FREE_TEXT + " Contact your administrator."}),
    (403, {**FREE_RULES, "message": "Upgrade to GitHub Pro"}),
    (403, {**FREE_RULES, "message": None}),
    (403, {**FREE_RULES, "message": [FREE_TEXT]}),
    (403, {"error": FREE_TEXT}),
    (403, [FREE_RULES]),
    (403, FREE_TEXT),
    (403, None),
    (401, FREE_RULES),
    (402, FREE_RULES),
    (404, FREE_RULES),
    (200, FREE_RULES),
])
def test_any_other_refusal_to_read_rules_is_protected(status, body):
    gh = free_plan(status=status, body=body)
    assert edited(gh).code == "protected" and gh.merges == []


@pytest.mark.parametrize("branch", [
    {**FREE_BRANCH, "protected": True},
    {**FREE_BRANCH, "protected": True, "protection": {"enabled": False}},  # «только наборы», а прочитать их нельзя
    {"name": "main", "protection": {"enabled": False}},  # поля protected нет
    {**FREE_BRANCH, "protected": None, "protection": {"enabled": False}},
    {**FREE_BRANCH, "protected": 0, "protection": {"enabled": False}},
    {**FREE_BRANCH, "protected": "false", "protection": {"enabled": False}},
])
def test_plan_refusal_is_not_trusted_unless_protected_is_exactly_false(branch):
    gh = free_plan(branch=branch)
    assert edited(gh).code == "protected" and gh.merges == []
