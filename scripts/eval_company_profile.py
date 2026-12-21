#!/usr/bin/env python3
"""Локальная оценка П5б по независимому эталону П5а. Сеть и база не нужны."""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from echo_api import audit_crawl, company_extract, query_norm  # noqa: E402
from tests.fixtures.company_profile import corpus  # noqa: E402

SENSITIVE_FIELDS = {"price_note", "experience", "facts"}


def key(text):
    """Основы значимых слов и числа. Пробелы в тысячах не меняют число."""
    text = re.sub(r"(?<=\d)[ \u00a0](?=\d{3}(?!\d))", "", (text or "").lower().replace("ё", "е"))
    nums = tuple(re.findall(r"\d+(?:[.,]\d+)?", text))
    words = [w for w in query_norm.tokens(text) if not w.isdigit()]
    return frozenset(query_norm.stems(words)), nums


def ordered(text):
    """Сохраняем числа на своих местах, отрицания, предлоги и порядок слов, включая повторения."""
    text = re.sub(r"(?<=\d)[ \u00a0](?=\d{3}(?!\d))", "", (text or "").lower().replace("ё", "е"))
    parts = re.findall(r"[a-zа-я]+|\d+(?:[.,]\d+)?|[%$€₽£+<>≤≥−-]", text)
    return tuple(query_norm.stems(parts))


def same(a, b):
    if not a or not b:
        return False
    if a.startswith("/") or b.startswith("/"):
        return a == b
    return bool(ordered(a)) and ordered(a) == ordered(b) and key(a) == key(b)


def quote_covers(value, quotes):
    """По умолчанию нужно все утверждение, а не подстрока без срока или условия."""
    return same(value, " ".join(quotes))


def _reference_excerpt(fact, expected):
    """Сокращение допустимо только в уже размеченной паре значение и источник."""
    if fact.get("status") != "found" or not fact.get("quotes"):
        return False
    value = fact.get("value")
    quotes = fact["quotes"]
    for ref in expected.get("facts", []):
        if not _matches(ref, fact):
            continue
        for e in ref.get("evidence", []):
            if e["page"] != fact.get("page_path"):
                continue
            original = [q["text"] for q in e["quotes"]]
            if len(original) == len(quotes) and all(_contains(src, q) for src, q in zip(original, quotes)):
                return True
            # Год основания может быть также записан в JSON-LD как одно число.
            if (
                fact["field"] == "experience"
                and len(original) == len(quotes) == 1
                and re.fullmatch(r"\d{4}", original[0])
                and same(value, f"с {original[0]} года")
                and same(quotes[0], f"Работаем с {original[0]} года")
            ):
                return True
    return False


def _contains(text, part):
    return bool(part) and " ".join(part.lower().split()) in " ".join((text or "").lower().split())


def _values(fact):
    if fact["field"] == "company":
        return [c["value"] for c in fact.get("candidates", [])]
    return [fact.get("value")]


def _matches(expected, actual):
    if expected["field"] != actual["field"] or expected["status"] != actual["status"]:
        return False
    if expected["status"] == "needs_input":
        # У конфликта значение эталона пустое. Сопоставляем позицию без суммы,
        # а наличие обеих сторон проверяем отдельно.
        item = expected.get("item") or ""
        words, nums = key(item)
        aw, an = key(actual.get("value"))
        prefix = ordered(item)
        return (
            bool(words)
            and words <= aw
            and all(n in an for n in nums)
            and ordered(actual.get("value"))[: len(prefix)] == prefix
        )
    return any(same(v, actual.get("value")) for v in _values(expected))


def _match_pairs(expected, actual):
    """Максимальное паросочетание исключает повторный учет одинаковых кандидатов."""
    owners = {}

    def assign(i, seen):
        for j, fact in enumerate(actual):
            if j in seen or not _matches(expected[i], fact):
                continue
            seen.add(j)
            if j not in owners or assign(owners[j], seen):
                owners[j] = i
                return True
        return False

    for i in range(len(expected)):
        assign(i, set())
    return {i: j for j, i in owners.items()}


def _extra(fact, rules):
    return any(
        fact["field"] in rule["fields"]
        and fnmatch.fnmatchcase(fact.get("page_path", ""), rule["pages"])
        and fact.get("status") == "found"
        and ("values" not in rule or fact.get("value") in rule["values"])
        for rule in rules
    )


def _forbidden(fact, expected):
    text = [fact.get("value") or "", fact.get("page_title") or "", *fact.get("quotes", [])]
    errors = []
    for item in expected.get("forbidden", []):
        if any(_contains(t, item["text"]) for t in text):
            errors.append("forbidden: " + item["text"])
    for item in expected.get("not_facts", []):
        if item["field"] in ("*", fact["field"]) and any(_contains(t, item["text"]) for t in text[:1]):
            errors.append("not_facts: " + item["text"])
    return errors


def _capture_text(capture):
    # Источники цитат, которые действительно получил извлекатель.
    values = [capture.get("title") or ""]
    values.extend((capture.get("meta") or {}).values())
    for key_name in ("headings", "blocks"):
        values.extend(x.get("text", "") for x in capture.get(key_name, []))

    def walk(x):
        if isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, (str, int, float)) and not isinstance(x, bool):
            values.append(str(x))

    walk(capture.get("ld") or [])
    return [" ".join(str(v).split()) for v in values if v]


def invariant_errors(facts, captures, expected):
    pages = {c["path"]: _capture_text(c) for c in captures}
    errors = []
    for f in facts:
        prefix = f"{f['field']}: {f.get('value')}"
        for err in _forbidden(f, expected):
            errors.append(prefix + " | " + err)
        if f.get("status") == "confirmed":
            errors.append(prefix + " | подтверждено без человека")
        sensitive = f["field"] in SENSITIVE_FIELDS
        if bool(f.get("sensitive")) != sensitive:
            errors.append(prefix + " | неверная классификация чувствительности")
        if sensitive and f.get("status") == "suggested":
            errors.append(prefix + " | чувствительное предложено системой")
        quotes = f.get("quotes") or []
        source = pages.get(f.get("page_path"), [])
        if not quotes or any(not any(_contains(line, q) for line in source) for q in quotes):
            errors.append(prefix + " | цитата не найдена в захвате")
        if sensitive and f.get("status") in ("found", "needs_input"):
            vw, vn = key(f.get("value"))
            qw, qn = key(" ".join(quotes))
            if (
                not vw <= qw
                or not set(vn) <= set(qn)
                or not (quote_covers(f.get("value"), quotes) or _reference_excerpt(f, expected))
            ):
                errors.append(prefix + " | чувствительное не покрыто цитатами")
    return errors


def _analysis(crawl, output, probe):
    if probe.get("status") != "ok":
        return {
            "status": "unavailable",
            "reason": probe.get("reason_code"),
            "pages_read": 0,
            "stop": None,
            "script_site": False,
            "service_reason": "probe_failed",
        }
    if crawl["status"] != "ok":
        # Эталон задает смысл причины. Служба сводит все такие случаи к probe_failed.
        if crawl.get("stop") == "robots" or "robots.txt" in (crawl.get("reason") or ""):
            reason = "robots"
        elif (probe.get("response") or {}).get("status", 0) >= 500:
            reason = "home_5xx"
        else:
            reason = "probe_failed"
        return {
            "status": "unavailable",
            "reason": reason,
            "pages_read": 0,
            "stop": crawl.get("stop"),
            "script_site": False,
            "service_reason": "probe_failed",
        }
    stop = crawl.get("stop")
    reason = (
        "script_site"
        if output["script_site"]
        else "blocked"
        if stop in ("errors", "limited")
        else "limit"
        if stop
        else None
    )
    return {
        "status": "partial" if reason else "done",
        "reason": reason,
        "service_reason": reason,
        "stop": stop,
        "pages_read": sum(p.get("status") == 200 for p in crawl.get("pages", [])),
        "script_site": output["script_site"],
    }


def evaluate(site, crawl, output):
    expected = site.expected
    facts = output["facts"]
    errors = invariant_errors(facts, crawl.get("captures") or [], expected)
    # Две стороны одного конфликта считаются одной записью черновика.
    scored = []
    conflict_groups = {}
    for f in facts:
        if f.get("status") == "suggested":
            continue
        if f.get("status") == "needs_input":
            group = f.get("group_key") or repr(f)
            if group in conflict_groups:
                continue
            conflict_groups[group] = True
        scored.append(f)
    gold = expected.get("facts", [])
    eligible = [f for f in scored if not _forbidden(f, expected)]
    pairs = _match_pairs(gold, eligible)
    # Индексы ниже относятся к scored, включая запрещенные записи.
    pairs = {i: next(j for j, f in enumerate(scored) if f is eligible[k]) for i, k in pairs.items()}
    used = set(pairs.values())
    missing = [g for i, g in enumerate(gold) if i not in pairs]
    extra = []
    accepted_extra = []
    for j, f in enumerate(scored):
        if j in used:
            continue
        if _extra(f, expected.get("extra_ok", [])) and not _forbidden(f, expected):
            accepted_extra.append(f)
        elif not _forbidden(f, expected) and any(_matches(g, f) for g in gold):
            # Несколько допустимых описаний компании могут совпасть с кандидатами
            # одной записи эталона. Полнота учитывает ее один раз, точность считает
            # каждое совпавшее значение корректным.
            continue
        else:
            extra.append(f)
    # Для конфликта должны присутствовать обе страницы с обеими ценами.
    for i, j in pairs.items():
        g, f = gold[i], scored[j]
        if not g.get("conflict"):
            continue
        group = [x for x in facts if x.get("group_key") == f.get("group_key") and x.get("status") == "needs_input"]
        for evidence in g.get("evidence", []):
            if not any(
                x.get("page_path") == evidence["page"]
                and all(any(_contains(q, v["text"]) for q in x.get("quotes", [])) for v in evidence["quotes"])
                for x in group
            ):
                errors.append("нет стороны конфликта: " + evidence["page"])
    analysis = _analysis(crawl, output, site.probe)
    analysis_errors = []
    target = expected.get("analysis", {})
    for field in ("status", "reason", "script_site", "stop", "pages_read"):
        if field in target and analysis.get(field) != target[field]:
            analysis_errors.append(f"{field}: {analysis.get(field)!r} != {target[field]!r}")
    if "status_in" in target and analysis["status"] not in target["status_in"]:
        analysis_errors.append("status не входит в status_in")
    paths = [p.get("url", "").split(site.host, 1)[-1] for p in crawl.get("pages", []) if p.get("status") == 200]
    for path in target.get("must_read", []):
        if path not in paths:
            analysis_errors.append("не прочитано: " + path)
    if "must_read_within" in target:
        first = paths[: target["must_read_within"]]
        for path in target.get("must_read", []):
            if path not in first:
                analysis_errors.append("не прочитано вовремя: " + path)
    for label, op in (("dropped_min", lambda a, b: a >= b), ("dropped_max", lambda a, b: a <= b)):
        for field, limit in expected.get(label, {}).items():
            if not op(output["dropped"].get(field, 0), limit):
                analysis_errors.append(f"{label}.{field}: {output['dropped'].get(field, 0)} / {limit}")
    actual_conflicts = sum(1 for group in conflict_groups)
    if "conflicts" in expected and actual_conflicts != expected["conflicts"]:
        analysis_errors.append(f"conflicts: {actual_conflicts} != {expected['conflicts']}")
    suggestions = [f for f in facts if f.get("status") == "suggested"]
    expected_suggestions = expected.get("suggested", [])
    suggestion_pairs = _match_pairs([{**g, "status": "suggested"} for g in expected_suggestions], suggestions)
    suggestion_missing = [g for i, g in enumerate(expected_suggestions) if i not in suggestion_pairs]
    suggestion_extra = [f for j, f in enumerate(suggestions) if j not in set(suggestion_pairs.values())]
    correct = sum(
        not _forbidden(f, expected) and (any(_matches(g, f) for g in gold) or _extra(f, expected.get("extra_ok", [])))
        for f in scored
    )
    denominator = len(scored)
    return {
        "site": site.name,
        "variant": site.variant,
        "expected": len(gold),
        "matched": len(pairs),
        "scored": denominator,
        "correct": correct,
        "recall": len(pairs) / len(gold) if gold else None,
        "precision": correct / denominator if denominator else None,
        "missing": missing,
        "unexpected": extra,
        "accepted_extra": accepted_extra,
        "suggestions": suggestions,
        "expected_suggestions": expected_suggestions,
        "suggestions_missing": suggestion_missing,
        "suggestions_extra": suggestion_extra,
        "dropped": output.get("dropped", {}),
        "invariant_errors": errors,
        "analysis": analysis,
        "analysis_errors": analysis_errors,
    }


def run_case(name, variant=None):
    site = corpus.load(name, variant)
    crawl = audit_crawl.crawl(
        site.probe, fetch=site.fetch, sleep=lambda _: None, capture="profile", order=company_extract.profile_order
    )
    output = company_extract.extract(crawl.get("captures") or [], site.probe)
    return evaluate(site, crawl, output)


def summarize(results):
    eligible = [r for r in results if r["recall"] is not None]
    precision = [r for r in results if r["precision"] is not None]
    return {
        "mean_recall": sum(r["recall"] for r in eligible) / len(eligible) if eligible else None,
        "mean_precision": sum(r["precision"] for r in precision) / len(precision) if precision else None,
        "micro_recall": sum(r["matched"] for r in results) / sum(r["expected"] for r in results)
        if sum(r["expected"] for r in results)
        else None,
        "micro_precision": sum(r["correct"] for r in results) / sum(r["scored"] for r in results)
        if sum(r["scored"] for r in results)
        else None,
    }


def fmt(n):
    return "—" if n is None else f"{n:.1%}"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="полный отчет в JSON")
    parser.add_argument("--strict", action="store_true", help="код 1 при недостижении порогов или нарушениях")
    args = parser.parse_args(argv)
    results = [run_case(n, v) for n in corpus.TYPES for v in corpus.variants(n)]
    summary = summarize(results)
    failed = (
        not results
        or summary["mean_recall"] is None
        or summary["mean_recall"] < 0.8
        or summary["micro_precision"] is None
        or summary["micro_precision"] < 0.95
        or any(
            (r["recall"] is not None and r["site"] not in ("minimal", "script_site") and r["recall"] < 0.6)
            or r["invariant_errors"]
            or r["analysis_errors"]
            for r in results
        )
    )
    if args.json:
        print(
            json.dumps(
                {"summary": summary, "thresholds_passed": not failed, "cases": results}, ensure_ascii=False, indent=2
            )
        )
    else:
        for r in results:
            label = r["site"] + ("/" + r["variant"] if r["variant"] else "")

            print(
                f"{label}: полнота {fmt(r['recall'])} ({r['matched']}/{r['expected']}), "
                f"точность {fmt(r['precision'])} ({r['correct']}/{r['scored']})"
            )
            print("  Отброшено: " + json.dumps(r["dropped"], ensure_ascii=False))
            print("  Состояние: " + json.dumps(r["analysis"], ensure_ascii=False))
            for field in (
                "missing",
                "unexpected",
                "invariant_errors",
                "analysis_errors",
                "suggestions_missing",
                "suggestions_extra",
            ):
                for item in r[field]:
                    print(
                        "  " + field + ": " + (json.dumps(item, ensure_ascii=False) if isinstance(item, dict) else item)
                    )
        print("Итог: " + json.dumps(summary, ensure_ascii=False))
        print("Пороги и проверки: " + ("пройдены" if not failed else "не пройдены"))
    return int(bool(args.strict and failed))


if __name__ == "__main__":
    raise SystemExit(main())
