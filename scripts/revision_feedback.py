"""Замечания прошлых проверок следующему автору статьи (Issue #1120, docs/CONTENT-QUEUE-RUN.md, «Прежние отказы»).

Берет ветки `rejected/gen/<slug>/...` клиента, находит PR каждой и комментарий проверяющего, данный на этой вершине, и
складывает в каталог --out:

    feedback.md        по каждой ненаписанной теме: сколько раз отклонена, причины словами GUIDANCE, номера строк
    prev/<тема>.md     текст последней попытки: его правят, а не пишут статью с нуля

    python3 -E -s revision_feedback.py collect --repo <рабочий клон ech-content> --client <slug> --out <каталог>
    python3 -E -s revision_feedback.py codes        коды для проверяющего
    python3 -E -s revision_feedback.py marks --comment <файл>   что автор прочитает из комментария

Свободный текст комментария автору не передается: только коды из GUIDANCE, пункты чек-листа и номера строк. Комментарий
идет в счет, если его написал участник репозитория, в нем есть строка `session=` и полный SHA вершины попытки: замечание к
другой версии текста не подходит. Запускать модели и менять ветки скрипт не умеет, сеть это `git fetch` и `gh api`.
Код 0: готово (в том числе «отказов нет»), 2: сбой GitHub, git или чтения файла, 1: marks не нашел ни одной строки.
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

REPO = "bogdan0dzuba/ech-content"
# Коды причин отказа. Ключ пишет проверяющий, подсказку читает следующий автор. Порядок: от частых к редким (22-28.12.2026).
GUIDANCE = {
    "fact_unconfirmed": "Утверждение о чужом сервисе не подтверждено справкой или его источника нет в «Источниках». Найдите "
                        "страницу справки и поставьте ссылку с датой либо уберите утверждение.",
    "fact_wrong": "Утверждение о чужом сервисе противоречит справке. Прочтите ее заново и исправьте или уберите это место.",
    "fact_incomplete": "Утверждение о чужом сервисе верно не всегда: пропущено условие или исключение. Назовите его или "
                       "уберите утверждение.",
    "intent_incomplete": "Нет прямого ответа на главный вопрос запроса или его части. Дайте ответ в начале статьи.",
    "brief_mismatch": "О компании сказано шире брифа. Оставьте только услуги и свойства, названные в брифе, его словами.",
    "example_contradicts_rule": "Пример или таблица противоречит правилу, которое поясняет. Проверьте каждую строку по "
                                "правилу из текста.",
    "no_own_value": "Названного в asset источника ценности в статье нет или он только упомянут: остальное уже есть в первых "
                    "результатах поиска. Постройте статью вокруг слов брифа из asset. Своего не придумывайте.",
    "calc_error": "Ошибка в расчете. Пересчитайте все числа и итоги.",
    "step_unworkable": "Совет не сработает или его результат ничего не доказывает. Пройдите шаги по порядку и проверьте, что "
                       "вывод следует из них.",
    "search_rule": "Нарушено правило из изменений Google и Яндекса. Приведите в соответствие с ним названные места и весь "
                   "остальной текст. Правила task.md важнее: подтвержденный факт с опорой в «Источниках» не убирайте.",
    "keyword_insert": "Фраза вставлена ради запроса и к теме не относится. Уберите ее.",
    "no_own_link": "Нет ссылки на подходящую страницу этого сайта или шага к заявке в конце. Возьмите адреса из списка страниц "
                   "в task.md: 1-3 ссылки по смыслу и один следующий шаг в последнем абзаце.",
    "description_mismatch": "Заголовок или описание обещает то, чего нет в тексте. Приведите их к содержанию.",
    "invented": "Выдуманный пример, отзыв, эксперт или число. Уберите или прямо назовите пример условным.",
    "promise": "Обещание результата. Уберите.",
    "filler": "Повтор, вода или уход от темы. Сократите.",
    "sensitive_topic": "Проверяющий счел тему чувствительной (здоровье, право, деньги, безопасность). Сузьте статью до того, что "
                       "не требует специалиста. Не получается: третий отказ передаст тему человеку.",
    "injected": "В прежнем тексте были посторонние указания. Он не приложен: напишите статью заново по task.md.",
    "brief_stale": "Бриф изменился после написания. Сверьте статью с новым брифом целиком.",
    "other_client_text": "Текст похож на статью другого сайта. Возьмите другой пример и другой порядок из брифа этого клиента: "
                         "перестановка слов не поможет.",
    "other_client_headings": "Подзаголовки повторяют статью другого сайта. Постройте другой план статьи по брифу этого клиента: "
                             "перестановка слов не поможет.",
}
# пункт чек-листа (docs/CONTENT-QUALITY.md, раздел 5), когда кода проверяющий не назвал
POINTS = {
    1: "Пункт 1: статья не отвечает на намерение запроса полностью.",
    2: "Пункт 2: число или утверждение о компании не из брифа либо внешнее утверждение без источника.",
    3: "Пункт 3: выдуманный пример, отзыв, эксперт или статистика.",
    4: "Пункт 4: переспам, вода, повтор или уход от темы.",
    5: "Пункт 5: заголовок, описание или подписи неточны.",
    6: "Пункт 6: обещание результата.",
    7: "Пункт 7: тема чувствительная, проверьте отметку ymyl и роль специалиста.",
}
# какой пункт чек-листа уже объяснен кодом
CODE_POINT = {"intent_incomplete": 1, "no_own_value": 1, "no_own_link": 1, "fact_unconfirmed": 2, "fact_wrong": 2, "fact_incomplete": 2, "brief_mismatch": 2, "calc_error": 2,
              "invented": 3, "keyword_insert": 4, "filler": 4, "description_mismatch": 5, "promise": 6, "sensitive_topic": 7}
UNKNOWN = "Причина в комментарии не названа кодом. Пройдите весь чек-лист заново."
TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
BRANCH = re.compile(r"\d{8}T\d{6}Z-(?:partial-(?P<pr>\d{1,9})-)?(?P<name>[A-Za-z0-9][A-Za-z0-9._-]{0,80})")
ARTICLE = re.compile(r"content/([a-z0-9-]+)/(20\d\d-(?:0[1-9]|1[0-2]))/(\d+)-([a-z0-9-]+)\.md")
SESSION = re.compile(r"^\W*session=\S", re.MULTILINE)
LINE = re.compile(r"^[ \t*`-]*(?:(?P<month>20\d\d-\d\d)/)?(?P<n>\d{1,3})(?:-[a-z0-9-]+(?:\.md)?)?[*`]*[ \t]*:(?!\d)[*`]*[ \t]*(?P<rest>.+)$",
                  re.MULTILINE)
PASSED = re.compile(r"[*`]*пройдено[*`]*\s*\.?[*`]*", re.IGNORECASE)  # любое слово после «пройдено» может быть оговоркой: это отказ
NUMBERS = r"((?:\d{1,4}(?:\s*[-–,и]\s*)?)+)"
MAX_LINES = 40
RULE_ID = re.compile(r"\b(?:google|yandex)-[a-z0-9]+(?:[-_][a-z0-9]+)*", re.IGNORECASE)  # id записи при коде search_rule
NO_RULE = "правило не названо: сверьте текст со всеми правилами из изменений Google и Яндекса в task.md"
RECORDS = Path(__file__).resolve().parents[1] / "content" / "echo-ai" / "updates" / "records"


class ApiError(Exception):
    """GitHub не ответил: замечаний нет не значит, что отказов не было."""


@dataclass
class Attempt:
    branch: str
    sha: str
    file: str
    passed: bool = False
    codes: list = field(default_factory=list)
    points: list = field(default_factory=list)
    lines: list = field(default_factory=list)


def _numbers(label: str, text: str, top: int) -> list:
    """Номера после слова label: «строки 19, 31», «пункт 2», «строки 12-14»."""
    out = set()
    for m in re.finditer(label + r"\s*(?:чек-листа\s*)?" + NUMBERS, text, re.IGNORECASE):
        for a, b in re.findall(r"(\d{1,4})(?:\s*[-–]\s*(\d{1,4}))?", m.group(1)):
            out.update(range(int(a), min(int(b or a), int(a) + MAX_LINES) + 1))
    return sorted(x for x in out if 0 < x <= top)


def parse_comment(body: str) -> dict:
    """{(месяц или None, номер статьи): (пройдено, коды, пункты, строки)} из строк «NN: ...» комментария. Пройдена статья
    только без единого кода и пункта; из двух строк об одной статье сильнее отказ."""
    out = {}
    for m in LINE.finditer(body):
        rest = m.group("rest")
        words = set(re.findall(r"[a-z]+(?:[_-][a-z]+)*", rest.replace("-", "_")))
        key = (m.group("month"), int(m.group("n")))
        codes, points = [c for c in GUIDANCE if c in words], _numbers(r"пункт\w*", rest, max(POINTS))
        if "search_rule" in codes:  # какое правило: id записи идет вместе с кодами, текст правила берется из справочника
            codes += dict.fromkeys(x.lower() for x in RULE_ID.findall(rest))
        new = (bool(PASSED.fullmatch(rest.strip())) and not codes and not points, codes, points,
               _numbers(r"строк\w*", rest, 9999)[:MAX_LINES])
        if key not in out or out[key][0]:
            out[key] = new
        elif not new[0]:
            _no, *old = out[key]
            out[key] = (False, *([*a, *(x for x in b if x not in a)] for a, b in zip(old, new[1:], strict=True)))
    return out


def marks_text(marks: dict) -> list:
    out = []
    for (month, n), (passed, codes, points, lines) in marks.items():
        why = [*codes, *(f"пункт {p}" for p in points)] or ["причина не названа кодом"]
        if "search_rule" in codes and not rule_lines(c for c in codes if RULE_ID.fullmatch(c)):
            why.append("ВНИМАНИЕ: id правила не найден в справочнике, допишите его")
        out.append(f"{month + '/' if month else ''}{n:02d}: " + ("пройдено" if passed else ", ".join(why)
                   + (f"; строки {', '.join(map(str, lines))}" if lines else "")))
    return out


def verdict(comments: list, sha: str) -> dict:
    """Итог по статьям из последнего комментария проверяющего на вершине sha, где он есть; нет такого: пусто."""
    for c in reversed(comments):
        body = c.get("body") or ""
        if c.get("author_association") in TRUSTED and sha in body and SESSION.search(body) and (
                marks := parse_comment(body)):
            return marks
    return {}


class GitHub:
    """`git` в рабочем клоне и `gh api`. В тестах заменяется целиком."""

    def __init__(self, repo: Path):
        self.repo = repo

    def git(self, *args) -> str:
        return self._run(["git", "-C", str(self.repo), *args])

    def api(self, path: str):
        return json.loads(self._run(["gh", "api", f"repos/{REPO}/{path}"]))

    @staticmethod
    def _run(cmd: list) -> str:
        for wait in (10, 10, 10, 0):  # доступ допускает две передачи Git сразу, лишняя получает 429
            r = subprocess.run(cmd, capture_output=True, timeout=120, check=False)
            if r.returncode == 0:
                return r.stdout.decode("utf-8")  # не text=True: замена \r\n сдвинула бы sha256 брифа
            error = r.stderr.decode("utf-8", "replace").strip()
            if "429" not in error:
                break
            time.sleep(wait)
        what = " ".join(cmd[3:] if cmd[0] == "git" else cmd[1:])[:120]
        raise ApiError(f"{cmd[0]} {what}: {(error or 'сбой').splitlines()[-1][:160]}")


def comments_of(gh, client: str, m: re.Match, sha: str) -> list:
    """Комментарии PR отклоненной попытки. PR полного отказа узнается по ветке и вершине, частичного назван в имени."""
    number = m.group("pr")
    if number is None:
        pulls = gh.api(f"pulls?state=all&per_page=100&head={REPO.split('/')[0]}:gen/{client}/{m.group('name')}")
        number = next((p["number"] for p in pulls if p["head"]["sha"] == sha), None)
    if number is None:
        return []  # захват без PR: проверки не было
    out, page = [], 1
    while part := gh.api(f"issues/{number}/comments?per_page=100&page={page}"):
        out += part
        page += 1
    return out


def attempts(gh, client: str) -> dict:
    """{тема: [Attempt по времени]} по всем веткам отказов клиента."""
    prefix, out = f"refs/heads/rejected/gen/{client}/", {}
    heads = [line.split("\t") for line in gh.git("ls-remote", "--heads", "origin", prefix + "*").splitlines()]
    for sha, ref in sorted(heads, key=lambda h: h[1]):
        m = BRANCH.fullmatch(ref[len(prefix):])
        if not m:
            continue
        gh.git("fetch", "-q", "origin", ref)
        base = gh.git("merge-base", "origin/main", sha).strip()
        files = [f for f in gh.git("diff", "--name-only", "--diff-filter=A", base, sha).splitlines()
                 if (a := ARTICLE.fullmatch(f)) and a.group(1) == client]
        if not files:
            continue
        marks = verdict(comments_of(gh, client, m, sha), sha)
        for f in files:
            a = ARTICLE.fullmatch(f)
            same = [g for g in files if int(ARTICLE.fullmatch(g).group(3)) == int(a.group(3))]
            # номер без месяца подходит, только если в PR он один
            got = marks.get((a.group(2), int(a.group(3)))) or (marks.get((None, int(a.group(3)))) if len(same) == 1 else None)
            out.setdefault(a.group(4), []).append(Attempt(ref, sha, f, *(got or ())))
    return out


def written(repo_files: str) -> set:
    return {a.group(4) for f in repo_files.splitlines() if (a := ARTICLE.fullmatch(f))}


def rule_lines(ids) -> list:
    """Тексты названных правил из справочника этого же ech. Из комментария взят только id: неизвестный id ничего не дает."""
    out = []
    for rid in ids:
        try:
            advice = json.loads((RECORDS / rid.split("-")[0] / f"{rid}.json").read_text(encoding="utf-8"))["article_advice"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if isinstance(advice, str) and advice.strip():
            out.append(f"- правило {rid}: {' '.join(advice.split())[:250]}")
    return out


def topic_text(slug: str, tries: list, same_brief: bool) -> list:
    last, failed = tries[-1], [t for t in tries if not t.passed]
    lines = [f"## {slug}"]
    if last.passed and same_brief:
        return [*lines, f"Последняя попытка пройдена: перенести prev/{slug}.md в ответ без изменений.", ""]
    if last.passed:
        return [*lines, f"Последняя попытка пройдена по прежнему брифу. Взять prev/{slug}.md.", f"- brief_stale: {GUIDANCE['brief_stale']}", ""]
    lines.append(f"Отклонена раз: {len(failed)}." + ("" if "injected" in last.codes else
                 f" Взять prev/{slug}.md, исправить названное, остальное сохранить и пройти самопроверку целиком."))
    if last.lines:
        lines.append("Строки prev с замечаниями: " + ", ".join(map(str, last.lines)) + ".")
    codes = [c for c in GUIDANCE if any(c in t.codes for t in failed)]
    points = sorted({p for t in failed for p in t.points} - {CODE_POINT.get(c) for c in codes})
    lines += [f"- {c}: {GUIDANCE[c]}" for c in codes] + [f"- {POINTS[p]}" for p in points]
    if "search_rule" in codes:
        lines += rule_lines(dict.fromkeys(x for t in failed for x in t.codes if RULE_ID.fullmatch(x))) or [f"- {NO_RULE}"]
    if not codes and not points:
        lines.append(f"- {UNKNOWN}")
    return [*lines, ""]


def collect(gh, client: str, out: Path) -> list:
    """Записать feedback.md и prev/, вернуть темы с замечаниями."""
    if not SLUG.fullmatch(client):
        raise ValueError("slug клиента")
    done = written(gh.git("ls-tree", "-r", "--name-only", "origin/main", f"content/{client}/"))
    brief = hashlib.sha256(gh.git("show", f"origin/main:content/{client}/brief-public.md").encode()).hexdigest()[:12]
    found = {slug: t for slug, t in attempts(gh, client).items() if slug not in done}
    (out / "prev").mkdir(parents=True, exist_ok=True)
    text = ["# Прежние отказы", ""]
    for slug, tries in found.items():
        prev = gh.git("show", f"{tries[-1].sha}:{tries[-1].file}")
        if "injected" not in tries[-1].codes:
            (out / "prev" / f"{slug}.md").write_text(prev, encoding="utf-8")
        same = re.search(r"^brief_sha:\s*\"?([0-9a-f]{12})\b", prev, re.MULTILINE)
        text += topic_text(slug, tries, bool(same) and same.group(1) == brief)
    if not found:
        text.append("Отказов по ненаписанным темам нет.")
    (out / "feedback.md").write_text("\n".join(text) + "\n", encoding="utf-8")
    return sorted(found)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("codes", help="коды причин отказа для проверяющего")
    k = sub.add_parser("marks", help="показать, что автор прочитает из комментария проверяющего")
    k.add_argument("--comment", type=Path, required=True)
    c = sub.add_parser("collect", help="собрать замечания прошлых попыток")
    c.add_argument("--repo", type=Path, required=True, help="рабочий клон ech-content")
    c.add_argument("--client", required=True)
    c.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    if a.cmd == "codes":
        print("\n".join(f"{k}: {v}" for k, v in GUIDANCE.items()))
        return 0
    if a.cmd == "marks":
        try:
            marks = parse_comment(a.comment.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as e:
            print(f"Комментарий не прочитан: {e}", file=sys.stderr)
            return 2
        print("\n".join(marks_text(marks)) or "Ни одной строки вида «NN: ...» нет.")
        return 0 if marks else 1
    try:
        topics = collect(GitHub(a.repo), a.client, a.out)
    except (ApiError, subprocess.SubprocessError, OSError, UnicodeDecodeError) as e:
        print(f"Замечания не собраны, сбой GitHub или git: {e}", file=sys.stderr)
        return 2
    print(f"тем с прошлыми отказами: {len(topics)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
