"""Раздел (рубрика) WordPress, в который выходят статьи: разбор списка с сайта и выбор раздела статей без человека.

Чистые функции, без сети и базы. Список читает адаптер (`WordPressAdapter.sections`), хранит `wp_credentials`.
Правило выбора намеренно узкое: раздел узнаем только по названию или адресу («Статьи», «Блог»). Если подходящего нет
или он не один, не угадываем: статья в «Портфолио» хуже статьи в рубрике по умолчанию, раздел выберет сотрудник.
"""
import html
import re
import unicodedata
from urllib.parse import unquote

LIMIT = 300  # разделов храним и показываем: самые наполненные
NAME_MAX = 200
MAX_ID = 2**31 - 1
DEPTH = 5  # уровней вложенности в названии
# порядок решает при равном числе записей
NAMES = ("статьи", "полезные статьи", "блог", "articles", "blog")
SLUGS = ("stati", "statyi", "statii", "poleznye-stati", "poleznye-statyi", "articles", "blog")
WORDS = frozenset({"статьи", "блог", "articles", "blog"})
# рубрика страниц под отрасли (docs/STRATEGY.md, раздел 5а): заводит ее человек, наши права рубрик не создают
SEGMENT_NAMES = ("отрасли", "по отраслям", "решения по отраслям", "отраслевые решения", "для кого", "industries")
SEGMENT_SLUGS = ("otrasli", "po-otraslyam", "resheniya-po-otraslyam", "otraslevye-resheniya", "dlya-kogo", "industries")
_BAD = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})


def _int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _text(value) -> str:
    """Название без сущностей HTML, управляющих и невидимых знаков (NUL не принимает PostgreSQL)."""
    if not isinstance(value, str):
        return ""
    plain = "".join(" " if unicodedata.category(ch) in _BAD else ch for ch in html.unescape(value[:2000]))
    return " ".join(plain.split())


def parse(items) -> list[dict] | None:
    """Ответ `/wp/v2/categories` в вид [{id, name, slug, parent, count}]. None: ответ неожиданной формы."""
    if not isinstance(items, list):
        return None
    out = []
    for it in items:
        if not isinstance(it, dict) or not _int(it.get("id")) or not 0 < it["id"] <= MAX_ID:
            return None
        slug = it.get("slug")
        out.append({"id": it["id"], "name": _text(it.get("name")) or "Без названия",
                    "slug": unquote(slug[:600]).lower() if isinstance(slug, str) else "",
                    "parent": it["parent"] if _int(it.get("parent")) else 0,
                    "count": max(0, min(it["count"], MAX_ID)) if _int(it.get("count")) else 0})
    return out


def pick(sections: list[dict]) -> int | None:
    """id раздела статей или None, если его нельзя назвать уверенно."""
    exact = []
    for s in sections:
        name = s["name"].lower()
        ranks = ([NAMES.index(name)] if name in NAMES else []) + ([SLUGS.index(s["slug"])] if s["slug"] in SLUGS else [])
        if ranks:
            exact.append((s["count"], -min(ranks), s["id"]))
    if exact:
        exact.sort(reverse=True)
        if len(exact) > 1 and exact[0][:2] == exact[1][:2]:
            return None
        return exact[0][2]
    similar = [s["id"] for s in sections if WORDS & set(re.findall(r"\w+", s["name"].lower()))]
    return similar[0] if len(similar) == 1 else None


def pick_segment(sections: list[dict]) -> int | None:
    """id рубрики для страниц под отрасли: точное название или адрес и ровно одна такая на сайте."""
    found = [s["id"] for s in sections if s["name"].lower() in SEGMENT_NAMES or s["slug"] in SEGMENT_SLUGS]
    return found[0] if len(found) == 1 else None


def shown(sections: list[dict]) -> list[dict]:
    """Для базы и кабинета: [{id, name, count}], название с родителями («Блог / Ремонт»), самые наполненные первыми."""
    by_id = {s["id"]: s for s in sections}
    out = []
    for s in sorted(sections, key=lambda s: (-s["count"], s["name"].lower(), s["id"]))[:LIMIT]:
        names: list[str] = []
        seen: set[int] = set()
        cur: dict | None = s
        while cur is not None and cur["id"] not in seen and len(names) < DEPTH:
            names.append(cur["name"])
            seen.add(cur["id"])
            cur = by_id.get(cur["parent"])
        out.append({"id": s["id"], "name": " / ".join(reversed(names))[:NAME_MAX], "count": s["count"]})
    return out
