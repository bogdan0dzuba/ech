"""Замер серверных тестов: покрытие по каждому тесту и кандидаты на объединение (Issue #1352, задача Т1).

Тесты и код не меняет. Нужны зависимости app/requirements.lock и requirements-test.lock, pytest-cov и одноразовая база PostgreSQL.

    export DATABASE_URL=postgresql+psycopg://echo@127.0.0.1:55432/echo ECHO_TESTS_ALLOW_TRUNCATE=1
    (cd app && alembic upgrade head)
    python3 scripts/measure_tests.py run --data /tmp/measure/coverage.db
    python3 scripts/measure_tests.py report --data /tmp/measure/coverage.db --out docs/research/test-merge-2026-12

run гоняет весь app/tests с покрытием строк и ветвей, контекст это тест. report читает базу покрытия и разбирает
тесты через ast. Отчет это список кандидатов на чтение, а не разрешение менять тесты: объединять можно только по
правилу мутаций (docs/research/code-simplification-2026-12.md, П6).
"""

import argparse
import ast
import collections
import csv
import difflib
import math
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
TESTS = APP / "tests"

# Больше стольких различающихся значений таблица перестает читаться: такая пара идет в класс B.
MAX_COLUMNS = 6
SIMILAR = 0.7

# Неприкосновенный набор (П6 плана): целые файлы по имени. Объединять только по мутациям и с полной приемкой.
PROTECTED_FILES = {
    "изоляция": r"(projects_isolation|schema_isolation|article_scope_keys|support_mode|support_tab_project|"
                r"content_admission|gh_guard|rev427_break)",
    "доступ и роли": r"(access_|account_switch|admin_team|admin_totp|login|password_|logout_all|work_access|"
                     r"client_invite|merge_rules|owner_from_code|vk_access|wp_credentials|wp_authorize|"
                     r"webmaster_rights|yandex_oauth|google_scopes|google_whitelist|author_admission|enc_coverage|"
                     r"body_limit|body_budget|rate_limit)",
    "деньги и расходы": r"(finance_|client_payments|payment_monthly|client_commerce|lead_credit|site_costs|"
                        r"sales_workspace|admin_ai_keys|ai_probe_runner|ai_probe_store)",
    "удаление и снятие": r"(client_delete|deletion_|brief_deletion|article_withdrawal|import_removed|database_cleanup)",
    "запреты публикатора": r"(publisher|publishing_|publish_connection|service_hold|site_off|delivery_limit|"
                           r"index_gate|repo_auto_merge)",
    "копии и восстановление": r"(backup_check|publisher_restore)",
    "миграции": r"(migrations_expanding)",
    # Сверх перечня плана: персональные данные, секреты и защита от чужого ввода.
    "персональные данные, секреты, чужой ввод": r"(brief_public|brief_export|audit_hardening|audit_claim_token|"
                                                r"live_page_escaped|github_app|notify_link|tilda_session|site_probe|own_sites)",
}
# Отдельные тесты в остальных файлах: по имени функции или по тексту тела.
PROTECTED_TESTS = {
    "изоляция": (r"foreign|other_(client|user|project|site|owner)|another_(client|user|project|site|owner)|stranger|"
                 r"isolat|leak|cross_(client|project)|two_(clients|projects|owners|sites)|do_not_(mix|see)|each_other|"
                 r"neighbo|чуж", r"чуж[ауоеи]|\bforeign\b|stranger|other_client"),
    "доступ и роли": (r"forbid|denied|anonym|unauth|\brole|permission|csrf|secret|token_not|admin_only|support_mode|"
                      r"member|admin|login|internal_(address|resolution)|private_address|ssrf|crypto|crypt|consent",
                      r"\b40[13]\b|support_mode|support_session"),
    "деньги и расходы": (r"budget|spend|cost|payment|price|money|limit", r"RouterAI|budget|spend"),
    "удаление и снятие": (r"delet|purge|erase|withdraw|revok|remove|disconnect|scrub|unlink",
                          r"\.delete\(|DELETE FROM"),
    "запреты публикатора": (r"hold|held|pause|paused|blocked|stopped|freeze|frozen|never_publish|not_publish|"
                            r"does_not_publish", r"hold_reason|publisher_guard|service_hold"),
    "персональные данные, секреты, чужой ввод": (r"escap|inject|internal_redirect|pii", r"\bpii\."),
    "гонки и блокировки": (r"race|concurrent|two_tabs|lock", r"pg_advisory|threading\."),
}

def run(data: Path, extra: list[str]) -> int:
    if not os.getenv("DATABASE_URL") or os.getenv("ECHO_TESTS_ALLOW_TRUNCATE") != "1":
        sys.exit("нужны DATABASE_URL одноразовой базы и ECHO_TESTS_ALLOW_TRUNCATE=1")
    data = data.resolve()
    data.parent.mkdir(parents=True, exist_ok=True)
    rc = data.parent / "measure.coveragerc"
    rc.write_text("[run]\nbranch = true\nparallel = true\ndata_file = %s\n" % data, encoding="utf-8")
    # ctrace: ядро sysmon (по умолчанию на Python 3.14) не умеет менять контекст на каждом тесте.
    env = dict(os.environ, COVERAGE_CORE="ctrace")
    cmd = [sys.executable, "-m", "pytest", "-q", "-n", "4", "--dist", "loadfile", "-p", "no:cacheprovider",
           "--cov=echo_api", "--cov-context=test", "--cov-report=", "--cov-config=%s" % rc, *extra]
    return subprocess.call(cmd, cwd=APP, env=env)


def read_coverage(data: Path):
    """nodeid -> {"run": дуги тела теста, "all": дуги вместе с фикстурами}; дуга это (файл, откуда, куда)."""
    con = sqlite3.connect("file:%s?mode=ro" % data.resolve(), uri=True)
    context = dict(con.execute("SELECT id, context FROM context"))
    files = dict(con.execute("SELECT id, path FROM file"))
    tests = collections.defaultdict(lambda: {"run": set(), "all": set()})
    for fid, cid, a, b in con.execute("SELECT file_id, context_id, fromno, tono FROM arc"):
        name, _, phase = context[cid].rpartition("|")
        if not name:
            continue
        arc = (files[fid], a, b)
        tests[name]["all"].add(arc)
        if phase == "run":
            tests[name]["run"].add(arc)
    if not tests:
        sys.exit("в базе покрытия нет дуг с контекстами тестов: запускайте через «run»")
    return tests


class Shape(ast.NodeTransformer):
    """Убирает значения: остается форма кода. Значения складываются в self.values по порядку."""

    def __init__(self):
        self.values = []

    def _data(self, node):
        self.values.append(ast.unparse(node))
        return ast.Name(id="VALUE", ctx=ast.Load())

    @staticmethod
    def _literal(node):
        if isinstance(node, ast.Constant):
            return True
        if isinstance(node, ast.UnaryOp):
            return isinstance(node.operand, ast.Constant)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return all(Shape._literal(e) for e in node.elts)
        if isinstance(node, ast.Dict):
            return all(k is not None and Shape._literal(k) for k in node.keys) and all(map(Shape._literal, node.values))
        return False

    def visit(self, node):
        if isinstance(node, ast.expr) and not isinstance(getattr(node, "ctx", None), ast.Store) and self._literal(node):
            return self._data(node)
        return super().visit(node)


def shape(statements):
    """(форма каждого оператора, значения всех операторов)."""
    forms, values = [], []
    for statement in statements:
        walker = Shape()
        clone = walker.visit(ast.parse(ast.unparse(statement)).body[0])
        forms.append(ast.dump(clone))
        values += walker.values
    return forms, values


def decorator_frame(node):
    """Декораторы без значений parametrize: имена колонок и прочие метки должны совпадать."""
    frame = []
    for dec in node.decorator_list:
        if isinstance(dec, ast.Call) and ast.unparse(dec.func).endswith("parametrize") and dec.args:
            frame.append("parametrize:" + ast.unparse(dec.args[0]))
        else:
            frame.append(ast.unparse(dec))
    return tuple(frame)


def without_docstring(body):
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        return body[1:]
    return body


def collect_functions(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = []

    def visit(body, prefix):
        for node in body:
            # Любой класс: pytest запускает и unittest.TestCase с любым именем (EngineTests, T).
            if isinstance(node, ast.ClassDef):
                visit(node.body, prefix + node.name + "::")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                statements = without_docstring(node.body)
                forms, values = shape(statements)
                first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
                out.append({
                    "name": prefix + node.name,
                    "scope": prefix,
                    "lines": node.end_lineno - first + 1,
                    "args": tuple(sorted(a.arg for a in node.args.args)),
                    "frame": decorator_frame(node),
                    "forms": forms,
                    "values": values,
                    "statement_lines": [s.end_lineno - s.lineno + 1 for s in statements],
                    "source": ast.unparse(node),
                })

    visit(tree.body, "")
    return out


def protected_file(name):
    return [category for category, pattern in PROTECTED_FILES.items() if re.search(pattern, name)]


def protected_test(function):
    short = function["name"].rsplit("::", 1)[-1]
    return [category for category, (by_name, by_body) in PROTECTED_TESTS.items()
            if re.search(by_name, short) or re.search(by_body, function["source"])]


def exact_groups(functions):
    """Класс A: одна и та же форма тела, различаются только значения."""
    buckets = collections.defaultdict(list)
    for f in functions:
        if f["forms"]:
            buckets[(f["scope"], f["args"], f["frame"], tuple(f["forms"]))].append(f)
    groups = []
    for members in buckets.values():
        if len(members) < 2:
            continue
        columns = [i for i in range(len(members[0]["values"])) if len({m["values"][i] for m in members}) > 1]
        if len(columns) > MAX_COLUMNS:
            continue
        rows = sum(max(1, math.ceil((sum(len(m["values"][i]) + 2 for i in columns) + 12) / 110)) for m in members)
        # Одна функция, parametrize на две строки обертки, строки таблицы; между функциями по две пустые строки.
        now = sum(m["lines"] + 2 for m in members)
        after = max(m["lines"] for m in members) + 2 + rows + 2
        if now > after:
            groups.append({"class": "A", "members": members, "now": now, "saved": now - after})
    return groups


def similar_groups(functions, run_arcs, taken, similar=SIMILAR, shortest=4):
    """Класс B: похожие операторы (не меньше similar) и покрытие тела не шире, чем у опорного теста.
    run_arcs=None: покрытие не учитывается (только для грубой границы сверху)."""
    rest = [f for f in functions if f["name"] not in taken and len(f["forms"]) >= shortest
            and (run_arcs is None or run_arcs.get(f["name"]))]
    rest.sort(key=lambda f: -len(f["forms"] if run_arcs is None else run_arcs[f["name"]]))
    used, groups = set(), []
    for base in rest:
        if base["name"] in used:
            continue
        members, saved = [base], 0
        for other in rest:
            if other["name"] in used or other is base:
                continue
            if (other["scope"], other["args"]) != (base["scope"], base["args"]):
                continue
            if run_arcs is not None and not run_arcs[other["name"]] <= run_arcs[base["name"]]:
                continue
            matcher = difflib.SequenceMatcher(None, base["forms"], other["forms"], autojunk=False)
            if matcher.ratio() < similar:
                continue
            common = sum(sum(other["statement_lines"][b:b + size]) for _, b, size in matcher.get_matching_blocks())
            unmatched = sum(other["statement_lines"]) - common
            members.append(other)
            saved += max(0, other["lines"] + 2 - unmatched - 1)
        if len(members) > 1 and saved:
            used.update(m["name"] for m in members)
            groups.append({"class": "B", "members": members, "now": sum(m["lines"] + 2 for m in members),
                           "saved": saved})
    return groups


def measure(path: Path, coverage):
    name = path.relative_to(APP).as_posix()
    functions = collect_functions(path)
    by_function = collections.defaultdict(list)
    for node in coverage:
        file, _, rest = node.partition("::")
        if file == name:
            by_function[rest.split("[", 1)[0]].append(node)

    run_arcs = {f["name"]: set().union(*(coverage[n]["run"] for n in by_function[f["name"]])) for f in functions
                if by_function[f["name"]]}
    nodes = {n: coverage[n]["run"] for members in by_function.values() for n in members}
    counts = collections.Counter(arcs and frozenset(arcs) for arcs in nodes.values() if arcs)
    no_own = no_own_param = 0
    for node, arcs in nodes.items():
        if arcs and (counts[frozenset(arcs)] > 1 or any(arcs < other for other in nodes.values())):
            no_own += 1
            no_own_param += "[" in node

    groups = exact_groups(functions)
    taken = {m["name"] for g in groups for m in g["members"]}
    groups += similar_groups(functions, run_arcs, taken)
    whole = protected_file(path.name)
    for g in groups:
        arcs = [run_arcs.get(m["name"], set()) for m in g["members"]]
        g["file"] = name
        g["same_coverage"] = bool(arcs[0]) and all(a == arcs[0] for a in arcs)
        g["protected"] = sorted(set(whole).union(*(protected_test(m) for m in g["members"])))
    tagged = {f["name"]: protected_test(f) for f in functions}
    return {
        "file": name,
        "functions": functions,
        "nodes": nodes,
        "lines": len(path.read_text(encoding="utf-8").splitlines()),
        "test_lines": sum(f["lines"] for f in functions),
        "no_own": no_own,
        "no_own_param": no_own_param,
        "unmeasured": sum(1 for arcs in nodes.values() if not arcs),
        "groups": groups,
        "whole": whole,
        "tagged": {} if whole else {k: v for k, v in tagged.items() if v},
    }


def repeated_setup(path: Path):
    """Строки, которые ушли бы, если одинаковое начало нескольких тестов файла вынести в фикстуру (задача Т14)."""
    tests = [n for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")]
    bodies = [[(ast.dump(s), s.end_lineno - s.lineno + 1) for s in without_docstring(t.body)] for t in tests]
    prefixes = collections.Counter(tuple(d for d, _ in b[:k]) for b in bodies for k in range(2, len(b) + 1))
    used, saved = set(), 0
    for key, count in sorted(prefixes.items(), key=lambda kv: (-len(kv[0]) * (kv[1] - 1), kv[0])):
        if count < 2:
            continue
        same = [i for i, b in enumerate(bodies) if i not in used and tuple(d for d, _ in b[:len(key)]) == key]
        if len(same) < 2:
            continue
        # Первый тест отдает строки в фикстуру, каждый получает аргумент, фикстуре нужно четыре строки обертки.
        gain = (len(same) - 1) * sum(n for _, n in bodies[same[0]][:len(key)]) - len(same) - 4
        if gain > 0:
            saved += gain
            used.update(same)
    return saved


def repeated_helpers(paths):
    """Одинаковые вспомогательные функции и классы в разных файлах: (групп, лишних строк)."""
    seen = collections.defaultdict(list)
    for path in paths:
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            has_tests = any(getattr(n, "name", "").startswith("test") for n in getattr(node, "body", []))
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and not node.name.startswith("test") and not has_tests:
                seen[ast.dump(node)].append(node.end_lineno - node.lineno + 1)
    copies = [lines for lines in seen.values() if len(lines) > 1]
    return len(copies), sum((len(lines) - 1) * (lines[0] + 2) for lines in copies)


class Anonymous(ast.NodeTransformer):
    """Убирает еще и имена переменных, функций и атрибутов: остается только строение кода."""

    def visit_Name(self, node):
        node.id = "N"
        return node

    def visit_Attribute(self, node):
        self.generic_visit(node)
        node.attr = "a"
        return node


def flattened(statements):
    """Операторы с развернутыми with, for и if: (форма без имен, число строк)."""
    out = []
    for s in statements:
        inner = getattr(s, "body", None)
        if isinstance(s, (ast.With, ast.AsyncWith, ast.For, ast.AsyncFor, ast.While, ast.If)) and inner:
            out.append(("block:" + type(s).__name__, inner[0].lineno - s.lineno))
            out += flattened([*inner, *getattr(s, "orelse", [])])
        else:
            walker = Shape()
            clone = walker.visit(ast.parse(ast.unparse(s)).body[0])
            out.append((ast.dump(Anonymous().visit(clone)), s.end_lineno - s.lineno + 1))
    return out


def loosest(path: Path, similar=0.5):
    """Самое мягкое из измеренных правил: имена и значения убраны, блоки развернуты, покрытие не учитывается."""
    functions = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            items = flattened(without_docstring(node.body))
            first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            functions.append((node.end_lineno - first + 1, [f for f, _ in items], [n for _, n in items]))
    functions.sort(key=lambda f: -len(f[1]))
    used, saved = set(), 0
    for i, base in enumerate(functions):
        if i in used:
            continue
        for j, other in enumerate(functions):
            if j <= i or j in used:
                continue
            matcher = difflib.SequenceMatcher(None, base[1], other[1], autojunk=False)
            if matcher.ratio() < similar:
                continue
            common = sum(sum(other[2][b:b + size]) for _, b, size in matcher.get_matching_blocks())
            gain = other[0] + 2 - (sum(other[2]) - common) - 1
            if gain > 0:
                saved += gain
                used.update((i, j))
    return saved


def bounds(results, paths):
    """Нарочно мягкие правила: сколько строк получилось бы, если строгие правила что-то теряют. Это не кандидаты."""
    any_columns = 0
    for r in results:
        buckets = collections.defaultdict(list)
        for f in r["functions"]:
            if f["forms"]:
                buckets[(f["scope"], f["args"], f["frame"], tuple(f["forms"]))].append(f)
        any_columns += sum(max(0, sum(f["lines"] + 2 for f in g) - (max(f["lines"] for f in g) + 4 + len(g)))
                           for g in buckets.values() if len(g) > 1)
    print("граница: одна форма при любом числе колонок, минус строк", any_columns)
    for similar in (0.7, 0.5):
        groups = [g for r in results for g in similar_groups(r["functions"], None, set(), similar, 2)]
        print("граница: сходство от %s без учета покрытия, функций" % similar, sum(len(g["members"]) for g in groups),
              "минус строк", sum(g["saved"] for g in groups))
    print("граница: самое мягкое правило (без имен, блоки развернуты), минус строк", sum(loosest(p) for p in paths))
    short = [f for r in results for f in r["functions"] if len(f["forms"]) < 4]
    print("класс B не смотрит тесты короче 4 операторов: функций", len(short), "строк", sum(f["lines"] for f in short))
    print("одинаковое начало тестов в фикстуры, минус строк", sum(repeated_setup(p) for p in paths))
    print("одинаковые помощники в разных файлах: групп %d, лишних строк %d"
          % repeated_helpers([*paths, TESTS / "helpers.py"]))


def write_tsv(path: Path, header, rows):
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, delimiter="\t", lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def report(data: Path, out: Path):
    coverage = read_coverage(data)
    paths = sorted(TESTS.glob("test_*.py"))
    results = [measure(path, coverage) for path in paths]
    out.mkdir(parents=True, exist_ok=True)

    holders = collections.Counter()
    for node in coverage.values():
        holders.update(node["all"])
    unique = {name for name, node in coverage.items() if any(holders[arc] == 1 for arc in node["all"])}

    def total(group_list, key, cls=None, protected=None):
        return sum(g[key] for g in group_list
                   if (cls is None or g["class"] == cls) and (protected is None or bool(g["protected"]) == protected))

    header = ["файл", "строк", "функций тестов", "тестов измерено", "без своих дуг", "из них параметризованные",
              "без измерения", "A: функций", "A: минус строк", "B: функций", "B: минус строк (верх)",
              "неприкосновенный"]
    rows = []
    for r in results:
        g = r["groups"]
        rows.append([r["file"], r["lines"], len(r["functions"]), len(r["nodes"]), r["no_own"], r["no_own_param"],
                     r["unmeasured"],
                     sum(len(x["members"]) for x in g if x["class"] == "A"), total(g, "saved", "A"),
                     sum(len(x["members"]) for x in g if x["class"] == "B"), total(g, "saved", "B"),
                     ", ".join(r["whole"]) or ("тестов: %d" % len(r["tagged"]) if r["tagged"] else "")])
    rows.sort(key=lambda row: (-(row[8] + row[10]), row[0]))
    write_tsv(out / "files.tsv", header, rows)

    groups = sorted((g for r in results for g in r["groups"]), key=lambda g: (g["class"], -g["saved"], g["file"]))
    write_tsv(out / "groups.tsv",
              ["класс", "файл", "функций", "строк сейчас", "минус строк", "покрытие тела одинаковое",
               "неприкосновенный", "тесты"],
              [[g["class"], g["file"], len(g["members"]), g["now"], g["saved"], "да" if g["same_coverage"] else "нет",
                ", ".join(g["protected"]), " ".join(m["name"] for m in g["members"])] for g in groups])

    protected = [[r["file"], ", ".join(r["whole"]), "весь файл"] for r in results if r["whole"]]
    for r in results:
        by_category = collections.defaultdict(list)
        for test, tags in r["tagged"].items():
            for tag in tags:
                by_category[tag].append(test)
        protected += [[r["file"], tag, " ".join(sorted(tests))] for tag, tests in sorted(by_category.items())]
    write_tsv(out / "protected.tsv", ["файл", "что защищает", "тесты"], protected)

    functions = [f for r in results for f in r["functions"]]
    nodes = {n: a for r in results for n, a in r["nodes"].items()}
    print("файлов тестов", len(results))
    print("строк в файлах тестов", sum(r["lines"] for r in results))
    print("строк в функциях тестов", sum(r["test_lines"] for r in results))
    print("функций тестов", len(functions))
    print("тестов измерено", len(nodes), "из них без измерения", sum(r["unmeasured"] for r in results))
    print("без своих дуг к соседу из файла", sum(r["no_own"] for r in results),
          "из них параметризованные", sum(r["no_own_param"] for r in results))
    print("держат дугу, которую больше не держит никто", len(unique))
    for cls in "AB":
        for flag, label in ((False, "обычные"), (True, "неприкосновенные")):
            chosen = [g for g in groups if g["class"] == cls and bool(g["protected"]) == flag]
            print("класс", cls, label, "групп", len(chosen), "функций", sum(len(g["members"]) for g in chosen),
                  "минус строк", total(chosen, "saved"),
                  "одинаковое покрытие в группах", sum(g["same_coverage"] for g in chosen))
    print("файлов целиком неприкосновенных", sum(bool(r["whole"]) for r in results),
          "функций в них", sum(len(r["functions"]) for r in results if r["whole"]),
          "отдельных функций в остальных", sum(len(r["tagged"]) for r in results))
    bounds(results, paths)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("step", choices=("run", "report"))
    parser.add_argument("--data", type=Path, required=True, help="база покрытия (coverage sqlite)")
    parser.add_argument("--out", type=Path, help="каталог таблиц отчета (для report)")
    args, extra = parser.parse_known_args()
    if args.step == "run":
        sys.exit(run(args.data, extra))
    if extra or not args.out:
        parser.error("report: нужен --out, других аргументов нет")
    report(args.data, args.out)


if __name__ == "__main__":
    main()
