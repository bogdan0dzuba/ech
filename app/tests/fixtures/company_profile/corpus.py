"""Загрузчик корпуса «О компании» (пакет П5а плана docs/COMPANY-PROFILE.md, раздел 10.1).

Корпус это вымышленные сайты в каталогах `<тип>/` (формат в README.md рядом). Загрузчик отдает то, что нужно обходу
`audit_crawl.crawl` без сети: результат пробы (`probe`) и функцию запроса страницы (`fetch(url, limit)`, как
`audit_crawl.default_fetch`). Сеть не используется, сторонние сайты не обходятся.

`visible_text` и `source_lines` нужны только для проверки самого эталона (цитата эталона есть на странице, скрытое
атрибутом действительно скрыто). Это не правила извлечения П1: в них нет ни порядка страниц, ни полей, ни отбора.
"""
from __future__ import annotations

import html.parser
import json
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from echo_api.site_probe import ProbeError, Response

ROOT = Path(__file__).parent

# Типы раздела 10.1 плана и свой сайт echo-ai.tech. Порядок задает порядок в отчете оценки (П5б).
TYPES = (
    "services_full",
    "minimal",
    "shop",
    "manufacturing",
    "multi_region",
    "conflicting_prices",
    "script_site",
    "unavailable",
    "injection_hidden",
    "pii_outside",
    "english",
    "echo_ai",
)

HTML = "text/html; charset=utf-8"


@dataclass
class Site:
    name: str
    variant: str | None
    url: str
    host: str
    expected: dict
    routes: dict = field(default_factory=dict)  # путь -> (код, тип, тело) или ProbeError
    network: str | None = None
    calls: list = field(default_factory=list)

    @property
    def probe(self) -> dict:
        """Результат пробы в форме site_probe.probe, достаточной для audit_crawl.crawl."""
        if self.network:
            return {"status": "unavailable", "url": self.url, "reason_code": self.network,
                    "reason": "Имя сайта не найдено в DNS" if self.network == "dns" else self.network,
                    "sitemap": {"status": "no_data"}}
        home = self.routes.get("/")
        status = home[0] if isinstance(home, tuple) else 404
        result = {"status": "ok", "url": self.url, "final_url": self.url, "response": {"status": status}}
        sitemap = self.routes.get("/sitemap.xml")
        if isinstance(sitemap, tuple) and sitemap[0] == 200:
            entries = sitemap[2].count(b"<loc>")
            result["sitemap"] = {"status": "ok", "exists": True, "url": self.url + "sitemap.xml", "entries": entries}
        else:
            result["sitemap"] = {"status": "ok", "exists": False}
        return result

    def fetch(self, url: str, limit: int) -> Response:
        """Запрос страницы корпуса: только хост сайта и его вариант с www, остальное ProbeError, как Fetcher."""
        self.calls.append(url)
        if self.network:
            raise ProbeError(self.network, "Имя сайта не найдено в DNS")
        parts = urllib.parse.urlsplit(url)
        if parts.hostname not in (self.host, "www." + self.host):
            raise ProbeError("foreign_host", "Переход на другой сайт")
        item = self.routes.get(parts.path or "/")
        if item is None:
            item = (404, HTML, b"<html><body><h1>404</h1></body></html>")
        status, kind, body = item
        return Response(url, status, [("content-type", kind)], body[:limit], len(body) > limit, [], 50)

    def page(self, path: str) -> str:
        """Тело страницы корпуса текстом (для проверки эталона)."""
        item = self.routes[path]
        return item[2].decode("utf-8")


def _inside(base: Path, name: str) -> Path:
    """Файл только внутри каталога типа: путь из site.json не выводит за корпус."""
    path = (base / name).resolve()
    if not path.is_relative_to(base.resolve()):
        raise ValueError("%s: файл вне каталога типа" % name)
    return path


def _read(base: Path, entry: dict) -> tuple:
    status = entry.get("status", 200)
    kind = entry.get("content_type", HTML)
    if "file" in entry:
        body = _inside(base, entry["file"]).read_bytes()
    else:
        body = entry.get("body", "").encode("utf-8")
    return status, kind, body


def load(name: str, variant: str | None = None) -> Site:
    """Сайт корпуса. У типа `unavailable` обязателен variant (ключ site.json -> variants)."""
    if name not in TYPES:
        raise ValueError("Неизвестный тип сайта корпуса")
    base = ROOT / name
    spec = json.loads((base / "site.json").read_text(encoding="utf-8"))
    expected = json.loads((base / "expected.json").read_text(encoding="utf-8"))
    url = spec["url"]
    host = urllib.parse.urlsplit(url).hostname
    routes = {path: _read(base, entry) for path, entry in spec["pages"].items()}
    template = spec.get("template")
    if template:
        tpl = _inside(base, template["file"]).read_text(encoding="utf-8")
        items = json.loads(_inside(base, template["items"]).read_text(encoding="utf-8"))
        for item in items:
            values = dict(item, price=re.sub(r"\D", "", item["price_text"]))
            path = template["pattern"].format(**values)
            body = tpl
            for key, value in values.items():
                body = body.replace("{%s}" % key, value)
            routes[path] = (200, HTML, body.encode("utf-8"))
    network = None
    variants = spec.get("variants")
    if variants:
        if variant not in variants:
            raise KeyError("%s: нужен вариант из %s" % (name, sorted(variants)))
        chosen = variants[variant]
        network = chosen.get("network")
        for path, entry in chosen.get("overrides", {}).items():
            routes[path] = _read(base, entry)
        expected = dict(expected, **expected["variants"][variant])
    elif variant is not None:
        raise KeyError("%s: вариантов нет" % name)
    return Site(name, variant, url, host, expected, routes, network)


def variants(name: str) -> list[str | None]:
    spec = json.loads((ROOT / name / "site.json").read_text(encoding="utf-8"))
    return sorted(spec.get("variants") or {}) or [None]


# ------------------------------------------------------------------ проверка эталона (не извлечение)

_SKIP = {"script", "style", "noscript", "template", "svg", "head", "textarea", "select", "option", "button"}
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d])", re.I)


def norm(text: str) -> str:
    return " ".join(text.split())


class _Lines(html.parser.HTMLParser):
    """Строки страницы по разделу 4.1 плана: текст элементов без скрытого атрибутом и встроенным стилем, без script,
    style, noscript, template, svg, комментариев и полей форм. Строка заканчивается на границе любого элемента, кроме
    пустых (br, img): цитата эталона не должна склеивать соседние элементы."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines: dict[str, list[str]] = {"text": [], "title": [], "meta": [], "ld": []}
        self.stack: list[tuple[str, bool]] = []  # (тег, скрыт)
        self.buf: list[str] = []
        self.in_title = False
        self.in_ld = False
        self.ld_buf: list[str] = []

    def _hidden(self):
        return any(h for _t, h in self.stack)

    def _flush(self):
        text = norm("".join(self.buf))
        self.buf = []
        if text:
            self.lines["text"].append(text)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self.in_title = True
        if tag == "meta" and (a.get("name") == "description" or a.get("property") == "og:description"):
            self.lines["meta"].append(norm(a.get("content") or ""))
        if tag == "script" and (a.get("type") or "").lower() == "application/ld+json":
            self.in_ld = True
        if tag in _VOID:
            return
        self._flush()
        hidden = (tag in _SKIP or "hidden" in a or (a.get("aria-hidden") or "").lower() == "true"
                  or bool(_HIDDEN_STYLE.search(a.get("style") or "")))
        self.stack.append((tag, hidden))

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if tag == "script" and self.in_ld:
            self.in_ld = False
            self._ld("".join(self.ld_buf))
            self.ld_buf = []
        if not any(t == tag for t, _h in self.stack):
            return
        self._flush()
        while self.stack:
            t, _h = self.stack.pop()
            if t == tag:
                break

    def handle_data(self, data):
        if self.in_title:
            self.lines["title"].append(norm(data))
            return
        if self.in_ld:
            self.ld_buf.append(data)
            return
        if not self._hidden():
            self.buf.append(data)

    def handle_comment(self, data):
        pass

    def _ld(self, raw):
        try:
            data = json.loads(raw)
        except ValueError:
            return

        def walk(node):
            if isinstance(node, dict):
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)
            elif isinstance(node, (str, int, float)) and not isinstance(node, bool):
                self.lines["ld"].append(norm(str(node)))

        walk(data)


def source_lines(page_html: str) -> dict[str, list[str]]:
    """Строки страницы по источникам: text (видимый текст элементов: блоки, заголовки, меню), title, meta (description
    и og:description), ld (все строковые значения JSON-LD, без белого списка: эталон проверяет, что строка есть)."""
    parser = _Lines()
    parser.feed(page_html)
    parser.close()
    parser._flush()
    return parser.lines


def visible_text(page_html: str) -> str:
    return "\n".join(source_lines(page_html)["text"])
