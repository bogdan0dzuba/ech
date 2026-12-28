"""События справочника обновлений поиска за неделю для недельного отчета (Issue #719, docs/WEEKLY-REPORT.md, п. 3, 9).

Справочник лежит в репозитории (`content/echo-ai/updates/records/<площадка>/<id>.json`, решение 63). Сервер его не видел:
в релиз попадали только статьи. Теперь выкат (deploy.yml) кладет записи в пакет API: `echo_api/assets/updates_records`.
Модуль читает их оттуда; рядом с репозиторием (тесты, локальный запуск) читает исходный каталог. Нет ни того, ни другого:
`available() == False`, отчет пишет «справочник недоступен», а не «событий не было».

Правила чтения: только записи с editorial_status = published и published_at не позже дня сборки; событие входит в неделю,
если его даты (event_date, при заданном end_date весь отрезок до него) пересекаются с неделей; незавершенное событие
без end_date считается днем event_date. Причину падения или роста справочник не называет, это решает читающий отчет.
Адрес события это якорь на нашей странице `/obnovleniya/<площадка>/#<id>`, а не источник.
Отчет и «Выводы» обещают обновления поиска Google и Яндекса (docs/WEEKLY-REPORT.md), поэтому берутся только площадки
`SEARCH_PLATFORMS` (Issue #1294); остальные разделы справочника, включая Bing, сюда не входят.
"""
import json
import logging
import pathlib
from datetime import date

log = logging.getLogger("echo_api.search_updates")

PACKED = pathlib.Path(__file__).resolve().parent / "assets" / "updates_records"
SOURCE = pathlib.Path(__file__).resolve().parents[2] / "content" / "echo-ai" / "updates" / "records"
MAX_EVENTS = 10
SEARCH_PLATFORMS = ("google", "yandex")  # отбор до предела MAX_EVENTS: чужие события не вытесняют нужные
IMPORTANCE_ORDER = {"major": 0, "minor": 1}
# темы справочника, которые могут менять показы и клики сайта; отчеты, документация и сбои кабинетов сюда не входят
RANKING_CATEGORIES = frozenset(("core", "spam", "link_spam", "helpful_content", "reviews", "page_experience",
                                "search_interface", "ai_search", "incident"))
# событие видит только часть людей (участники теста, подписчики, включившие функцию сами): общие показы и клики сайта
# оно не меняет, причиной падения статьи не считается (Issue #1730); коды из taxonomy.json
LIMITED_STATUS, OPT_IN_SCOPE = "limited", "opt_in"


def root() -> pathlib.Path | None:
    """Каталог записей: пакет релиза или исходный каталог репозитория; None, если нет ни того, ни другого."""
    for path in (PACKED, SOURCE):
        if path.is_dir():
            return path
    return None


def available() -> bool:
    return root() is not None


def _day(value) -> date | None:
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _records(base: pathlib.Path) -> list[dict]:
    out = []
    for path in sorted(base.glob("*/*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("справочник обновлений: файл не прочитан")  # имя файла не пишем: нужен только факт
            continue
        if isinstance(data, dict):
            out.append(data)
    return out


def week_events(first: date, last: date, today: date, base: pathlib.Path | None = None) -> list[dict] | None:
    """Обновления поиска Google и Яндекса (`SEARCH_PLATFORMS`), пересекающие неделю first..last, не больше MAX_EVENTS
    (существенные первыми, затем по дате); None, если справочника нет."""
    base = base or root()
    if base is None:
        return None
    found = []
    for rec in _records(base):
        if rec.get("editorial_status") != "published":
            continue
        published = _day(rec.get("published_at"))
        if published is None or published > today:
            continue
        start = _day(rec.get("event_date"))
        if start is None:
            continue
        end = _day(rec.get("end_date")) or start
        if end < start or start > last or end < first:
            continue
        platform, rid = rec.get("platform"), rec.get("id")
        if platform not in SEARCH_PLATFORMS or not isinstance(rid, str):
            continue
        found.append({"id": rid, "platform": platform, "title": str(rec.get("title") or "")[:200],
                      "event_date": start.isoformat(), "end_date": _day(rec.get("end_date")) and end.isoformat(),
                      "importance": rec.get("importance") if rec.get("importance") in IMPORTANCE_ORDER else "minor",
                      "status": str(rec.get("status") or "")[:30], "link": "/obnovleniya/%s/#%s" % (platform, rid)})
    found.sort(key=lambda e: (IMPORTANCE_ORDER[e["importance"]], e["event_date"], e["id"]))
    return found[:MAX_EVENTS]


def ranking_updates(system: str, first: date, last: date, today: date, base: pathlib.Path | None = None):
    """Обновления выдачи одной системы, пересекающие дни first..last, для правил улучшения статей
    (article_opportunities.Update); None, если справочника нет. Анонс без запуска не событие, событие с ограниченным
    охватом (LIMITED_STATUS, OPT_IN_SCOPE) выдачу для всех не меняет и тоже не берется. Событие без end_date
    незакончено, только если его статус «Развертывается», иначе это событие одного дня."""
    from echo_api.article_opportunities import Update

    base = base or root()
    if base is None:
        return None
    out = []
    for rec in _records(base):
        start, published = _day(rec.get("event_date")), _day(rec.get("published_at"))
        if (rec.get("platform") != system or rec.get("category") not in RANKING_CATEGORIES
                or rec.get("editorial_status") != "published" or rec.get("status") in ("announced", LIMITED_STATUS)
                or rec.get("scope") == OPT_IN_SCOPE
                or start is None or published is None or published > today or not isinstance(rec.get("id"), str)):
            continue
        end = _day(rec.get("end_date"))
        if end is None and rec.get("status") != "rolling_out":
            end = start
        if start <= last and (end is None or end >= first):
            out.append(Update(rec["id"], start, end))
    return tuple(sorted(out, key=lambda u: (u.event_date, u.id)))
