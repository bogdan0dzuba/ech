"""Правила улучшения статей и карточка редактора, версия 2 (Issue #859, план #856, исследование 18.12, раздел 8).
Версия 2 (Issue #2069): две ситуации по одному последнему окну, «не показывают» и «показывают, но не открывают».

Что решает. По числам одной вышедшей статьи выбрать одно: одна правка с основанием и конкурирующим объяснением,
«оставить как есть» с причиной, «наблюдение продолжается», «нет данных» или «вне охвата». Детерминированные правила без
внешней модели и без сетевых вызовов: функция decide получает готовые числа (ArticleInput) и ничего не читает сама.
Числа клиента подает адаптер article_review (недельный отчет и карточка статьи); сам модуль базу не читает, правила
проверены на синтетике (EXAMPLES и тесты).

Правила честности (AGENTS.md, «Отчеты клиентам», решения 110 и 805, перечень #856):
- нет данных не ноль: отсутствующий источник это «нет данных» с причиной, а не нулевая строка;
- охват считается по системе (перечень #856, п. 7; решение 868): статья вне сбора системы (Google: место дальше
  потолка article_results.MAX_PAGES, вызов Search Console на статью; Яндекс и чтение: нет строки дня статьи) дает
  «нет данных» по этой системе, числа других систем остаются; на всю статью «вне охвата» только снятая статья и
  неоднозначная привязка адреса;
- источник с неполным днем, выборкой или сменой версии разметки в правилах не участвует («нет данных» по источнику);
- минуты, заявки и позиции в общий балл не складываются, Яндекс и Google считаются отдельно, у каждой системы свои
  окна и свой разрыв в кликах;
- срабатывания целей это не принятые заявки, визиты с целью это не заявки: в карточке три разных числа;
- задачи «переписать» и «удлинить» в правилах нет: допустимые правки только из ACTIONS (заголовок по проверенному
  содержанию, один переход к услуге, проверка техники, исправление измерения или формы), и только при надежных данных;
- быстрый полезный ответ (ответ в начале статьи) при редком дочтении сохраняется как есть.

Пороги предварительные (выбраны до реальных данных, решение в docs/decisions/ этого PR): их меняет PR с новой
RULES_VERSION после двух полных периодов реальных данных, не правка числа по результату.
"""
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from math import isfinite, sqrt
from statistics import NormalDist

RULES_VERSION = 2
SYSTEMS = ("yandex", "google")
MIN_AGE_DAYS = 28  # раньше судить рано: статья не прошла полного окна
CTR_MIN_IMPRESSIONS = 200  # показов системы в каждом окне: меньше это малая выборка
CTR_MIN_GAP = 10.0  # разрыв в кликах, ниже которого правка заголовка не окупает риск
POSITION_SHIFT = 0.5  # допуск средней позиции между окнами в каждом сегменте: больше это «сменилась позиция»
WILSON_LEVEL = 0.95  # консервативный фильтр: нижняя граница доли до, верхняя после (раздел 7 исследования)
DROP_PCT = 30  # падение кликов статьи в системе, процентов и больше
DROP_MIN_CLICKS = 50  # кликов в прошлом окне: меньше это малая выборка, падение не считается
GROUP_DROP_PCT = 30  # падение кликов остального сайта (без статьи) в той же системе: падает вся группа
CONTROL_MAX_SHARE = 50  # доля статьи в кликах сайта прошлого окна, процентов: выше контроля «остальной сайт» нет
SEGMENT_MIN_IMPRESSIONS = 50  # показов сегмента в каждом окне: меньше, и сегмент в разрыве доли кликов не учитывается
SETTLE_DAYS = 7  # после конца обновления поиска ждать еще полную неделю
READ_MIN_VIEWS = 100  # просмотров материала за окно: меньше это малая выборка для чтения
READ_LOW = 15.0  # дочтений от всех просмотров, процентов: ниже это «дочитывают редко»
READ_GOOD = 30.0  # дочтений от всех просмотров, процентов: не ниже это «читают хорошо»
GOALS_ENOUGH = 5  # визитов с целью за окно: «заявок достаточно» для правила о редком дочтении
ENTRIES_MIN = 100  # входов из поиска за окно: меньше нельзя судить об отсутствии целевых визитов
RARE_CTR = 2.0  # доля кликов, процентов: если и верхняя граница ниже, статью почти не открывают
RARE_POSITION = 10.0  # средняя позиция до первой страницы включительно: дальше не открывают из-за места, не заголовка
SITE_SHOWS_MIN = 200  # показов всего сайта за окно: меньше, и дело не в статье, а в сайте
COMMERCIAL = frozenset(("покупка", "сравнение"))  # intent карточки статьи (docs/CONTENT-QUALITY.md, раздел 3)
INFORMATIONAL = frozenset(("обучение", "навигация"))

STATUSES = {
    "recommendation": "Одна правка",
    "technical": "Техническая задача вместо редакционной",
    "keep": "Оставить как есть",
    "observe": "Наблюдение продолжается",
    "no_data": "Нет данных",
    "out_of_scope": "Вне охвата",
}
SITUATIONS = {
    "ctr_drop": "Снижается доля кликов при той же позиции",
    "low_read_leads_ok": "Дочитывают редко, целевых визитов достаточно",
    "quick_answer": "Короткая статья сразу отвечает",
    "reads_no_leads": "Читают, но целевых визитов нет",
    "drop_after_update": "Падение после обновления поиска",
    "not_shown": "Яндекс не показывает статью",
    "shown_not_opened": "Яндекс показывает статью, но ее почти не открывают",
    "little_data": "Мало данных",
}
ACTIONS = {
    "retitle": "Уточнить заголовок по уже проверенному содержанию статьи: адрес и текст не меняются. После правки "
               "проверить, что поиск показывает новый заголовок",
    "add_service_link": "Добавить один ясный переход к подходящей услуге возле ответа: текст статьи не меняется",
    "check_technical": "Сначала проверить технические причины: индексацию, канонический адрес, доступность страницы и "
                       "перенос адресов. Редакционную правку не предлагать, пока общая динамика не отделена",
    "fix_measurement": "Исправить измерение чтения (разметку статьи или счетчик) и собрать новую базу. Тексту "
                       "правка не нужна",
    "fix_form": "Исправить форму или цель на странице. Тексту правка не нужна",
}
COMPETING = {
    "ctr_drop": "Мог измениться состав запросов (больше небрендовых, другой регион, другие устройства), появиться "
                "готовый ответ или новый вид выдачи, поиск мог сам переписать заголовок. До правки сверить нынешний "
                "вид выдачи и сопоставимую контрольную страницу",
    "reads_no_leads": "Намерение читателей может быть информационным, регион не тот, переход мог уйти на другой домен, "
                      "цель может быть настроена неверно, цикл покупки длинный",
    "drop_after_update": "Падение могли дать спрос, сезонность, сбой сервера, закрытие индексации, смена канонического "
                         "адреса или редизайн, а не обновление поиска",
    "low_read_leads_ok": "Ответ или форма стоят в начале, путь короткий, таблица с ценами видна сразу, внизу длинный "
                         "подвал: редкое дочтение не означает плохой текст",
    "not_shown": "Страницы может не быть в поиске, запрос могут почти не спрашивать, или поиск выбирает другую "
                 "страницу сайта. Сначала проверить, что страница в поиске",
    "shown_not_opened": "Показы могли идти по чужому для статьи запросу, ответ мог быть виден прямо в выдаче. До "
                        "правки сверить запросы и нынешний вид выдачи",
    "quick_answer": "Выход сразу после ответа мог означать и неудовлетворенность, но малое время и одиночный просмотр "
                    "сами по себе задачи не создают",
}
REASONS = {
    # вне охвата
    "withdrawn": "статья снята с публикации",
    "not_in_collection": "статья вне сбора чисел этой системы (у Google потолок публикаций сборщика)",
    "attribution_ambiguous": "адрес статьи неоднозначно привязан к публикации: числа могут быть чужими",
    # нет данных по источнику
    "not_collected": "источник еще не собирается",
    "window_missing": "нет одного из двух окон сравнения",
    "window_incomplete": "в окне есть неполный или неокончательный день",
    "segments_mismatch": "разбивка по сегментам (устройства, регионы) в двух окнах несравнима или окно пусто",
    "windows_not_adjacent": "окна сравнения разной длины, перекрываются или идут не подряд: сравнивать нельзя",
    "sampled": "данные получены по выборке",
    "markup_changed": "в окне сменилась версия разметки статьи",
    "goal_not_checked": "цель не проверена: нельзя судить о целевых визитах",
    "purpose_unknown": "назначение статьи (намерение карточки) неизвестно: главная мера не выбрана",
    # технические
    "read_counts_inconsistent": "числа чтения противоречат друг другу (должно быть дочтений <= доскроллов <= "
                                "просмотров, время не меньше нуля): ошибка измерения, числа не исправляются",
    "search_counts_inconsistent": "числа поиска невозможны (клики больше показов или меньше нуля, позиция меньше 1 "
                                  "или не число): "
                                  "ошибка измерения, числа не исправляются",
    "goal_counts_inconsistent": "числа целевых действий невозможны (меньше нуля, визитов с целью больше входов из "
                                "поиска или срабатываний целей): ошибка измерения, числа не исправляются",
    "form_broken": "форма или цель на странице не работает",
    # наблюдение
    "too_young": "статья младше 28 дней: рано судить",
    "age_unknown": "дата выхода статьи неизвестна или неверна",
    "small_sample": "объем мал: продлить наблюдение целыми неделями",
    "update_in_progress": "идет обновление поиска или не прошла полная неделя после его конца",
    "updates_unknown": "справочник обновлений поиска недоступен: падение не отделить от обновления",
    "no_control": "нет чисел остального сайта в той же системе (или статья дает больше половины его кликов): "
                  "общую динамику не отделить",
    "drop_no_update": "клики упали без подтвержденного обновления поиска: редакционной правки нет, сначала спрос и "
                      "техника",
    "position_changed": "средняя позиция сменилась: доля кликов сравнима только при той же позиции",
    "position_unknown": "у части показов нет позиции",
    "gap_not_proven": "разрыв в кликах не выходит за неопределенность малой доли",
    # оставить
    "group_drop": "падает весь остальной сайт в этой системе: индивидуальная правка статьи не обоснована",
    "leads_ok": "целевых визитов достаточно: форму ниже не опускать, введение не удлинять",
    "quick_answer_ok": "статья сразу дает ответ: редкое дочтение и малое время задачи не создают",
    "info_ok": "статья информационная: отсутствие целевых визитов для нее не сбой",
    "no_basis": "оснований для правки нет",
}
NOT_A_LEAD = "срабатывания целей и визиты с целью не равны принятым заявкам"
LIMITATIONS = {
    "no_segments": "разбивки по устройствам нет: поправки на состав аудитории нет",
    "updates_unknown": "справочник обновлений поиска недоступен",
    "update_in_window": "в окнах сравнения было обновление поиска этой системы",
    "segments_merged": "у части сегментов меньше 50 показов в одном из окон: они не учтены, крупные считаются "
                       "раздельно",
    "other_system_no_data": "по другой системе поиска нет данных: решение только по одной",
}
UNCHANGED = {
    "retitle": ["адрес страницы", "текст статьи", "ссылки и форма", "счетчик и цели"],
    "add_service_link": ["адрес страницы", "заголовок", "текст ответа", "счетчик и цели"],
    "check_technical": ["текст статьи", "заголовок"],
    "fix_measurement": ["текст статьи", "заголовок"],
    "fix_form": ["текст статьи", "заголовок"],
}


# ---------- входы ----------

@dataclass(frozen=True)
class Segment:
    """Числа поиска одного сегмента за окно: показы, клики, средняя позиция, взвешенная показами (None: нет)."""
    name: str
    impressions: int
    clicks: int
    position: float | None


@dataclass(frozen=True)
class Window:
    """Окно сравнения: даты включительно; complete: каждый день окна прочитан целиком и окончательно (по дню, не по
    наличию строки сегмента: только тогда сегмент без строки это ноль показов); сегменты не пересекаются, при
    отсутствии разбивки один сегмент «all»."""
    first: date
    last: date
    complete: bool
    segments: tuple[Segment, ...]


@dataclass(frozen=True)
class Update:
    """Подтвержденное обновление поиска системы (справочник /obnovleniya/, search_updates): end None - не закончено."""
    id: str
    event_date: date
    end_date: date | None


@dataclass(frozen=True)
class Search:
    """Поиск одной системы по адресу статьи: два соседних окна одной длины, контроль (клики всего сайта той же
    системы в тех же окнах, вместе со статьей: правила вычитают ее сами) и обновления. updates None: справочник
    недоступен; пустой кортеж: обновлений не было."""
    system: str
    before: Window | None
    after: Window | None
    site_clicks_before: int | None = None
    site_clicks_after: int | None = None
    updates: tuple[Update, ...] | None = ()
    reason: str | None = None  # источник закрыт: код причины («not_collected» и т. п.)
    site_shows_after: int | None = None  # показы всего сайта за окно after; None: нет данных, «не показывают» не решить


@dataclass(frozen=True)
class Goals:
    """Целевые действия через статью за окно (вклад статей #864). entries: входы из поиска; goal_visits: визиты с целью
    среди этих входов; goal_reaches: срабатывания целей; accepted: подтвержденные клиентом обращения (обычно нет
    данных)."""
    entries: int | None
    goal_visits: int | None
    goal_reaches: int | None = None
    accepted: int | None = None
    goal_checked: bool = False
    form_broken: bool = False
    complete: bool = True
    sampled: bool = False


@dataclass(frozen=True)
class Reading:
    """Чтение материала за окно (контентная аналитика Метрики, после #858): просмотры V, доскроллы S, дочтения R,
    сумма секунд активности."""
    views: int
    full_scroll: int
    full_read: int
    involved_seconds: int | None = None
    complete: bool = True
    sampled: bool = False
    markup_changed: bool = False


@dataclass(frozen=True)
class Coverage:
    attribution_ok: bool = True
    withdrawn: bool = False


@dataclass(frozen=True)
class ArticleInput:
    """Все, что правила знают о статье. purpose: intent карточки статьи (None: неизвестно); answer_first: ответ
    виден в начале статьи (отметка редактора, None: не отмечено)."""
    subject: str
    age_days: int | None
    purpose: str | None = None
    answer_first: bool | None = None
    coverage: Coverage = field(default_factory=Coverage)
    search: tuple[Search, ...] = ()
    goals: Goals | None = None
    reading: Reading | None = None


def google_in_collection(rank: int, cap: int | None = None) -> bool:
    """Охват Google по месту статьи в списке сборщика Search Console (новые первыми, с 1): потолок есть только у
    Google, где вызов идет на статью (решение 868). cap по умолчанию article_results.MAX_PAGES (одно число для
    сборщика, экрана и правил). Вне сбора адаптер подает Search("google", None, None, reason="not_in_collection").
    У Яндекса и чтения потолка нет: охват задает наличие строки дня статьи."""
    if cap is None:
        from echo_api import article_results
        cap = article_results.MAX_PAGES
    return 1 <= rank <= cap


# ---------- арифметика ----------

def pct(num: int | None, den: int | None) -> float | None:
    """Доля в процентах с округлением до 0,1 половиной вверх (выбор Echo); делитель ноль или нет данных: None."""
    if num is None or den is None or den <= 0:
        return None
    return float((Decimal(num) * 100 / Decimal(den)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def wilson(k: int, n: int, level: float = WILSON_LEVEL) -> tuple[float, float]:
    """Интервал Уилсона для доли k из n (n > 0)."""
    z = NormalDist().inv_cdf((1 + level) / 2)
    p = k / n
    center = p + z * z / (2 * n)
    radius = z * sqrt((p * (1 - p) + z * z / (4 * n)) / n)
    den = 1 + z * z / n
    return max(0.0, (center - radius) / den), min(1.0, (center + radius) / den)


def _sum(window: Window) -> dict:
    shows = sum(s.impressions for s in window.segments)
    clicks = sum(s.clicks for s in window.segments)
    known = all(s.position is not None for s in window.segments if s.impressions > 0)
    position = (round(sum(s.impressions * s.position for s in window.segments if s.impressions > 0) / shows, 2)
                if shows > 0 and known else None)
    return {"from": window.first.isoformat(), "to": window.last.isoformat(), "impressions": shows, "clicks": clicks,
            "ctr": pct(clicks, shows), "position": position}


def _r(code: str) -> dict:
    return {"code": code, "text": REASONS[code]}


# ---------- оценка источников ----------

def _bad_segment(x: Segment) -> bool:
    ints = all(isinstance(v, int) and not isinstance(v, bool) for v in (x.impressions, x.clicks))
    position_bad = x.position is not None and (
        isinstance(x.position, bool) or not isinstance(x.position, (int, float)) or not isfinite(x.position)
        or x.position < 1)
    return not ints or not 0 <= x.clicks <= x.impressions or position_bad


def _search_state(s: Search) -> dict:
    """{"ok": bool, "reason": код | None, "error": bool, "before": числа, "after": числа} одной системы. Числа окон
    отдаются только у годного источника: неполное или несопоставимое окно на экран не идет."""
    out = {"system": s.system, "ok": False, "reason": None, "error": False, "before": None, "after": None}
    if s.reason:
        out["reason"] = s.reason
        return out
    if s.before is None or s.after is None:
        out["reason"] = "window_missing"
        return out
    if any(_bad_segment(x) for w in (s.before, s.after) for x in w.segments):
        out.update(reason="search_counts_inconsistent", error=True)
        return out
    b, a = s.before, s.after
    if b.last < b.first or a.last < a.first or (b.last - b.first) != (a.last - a.first) or \
            a.first != b.last + timedelta(days=1):
        out["reason"] = "windows_not_adjacent"
        return out
    if not (b.complete and a.complete):
        out["reason"] = "window_incomplete"
        return out
    # сегмент без строки в полном окне это ноль показов (API систем нулевых строк не отдают); несравнимы только
    # пустое окно, смесь «all» с разбивкой и разбивка без общего сегмента (устройства в одном окне, регионы в другом)
    names = {x.name for w in (b, a) for x in w.segments if x.impressions > 0}
    common = {x.name for x in b.segments if x.impressions > 0} & {x.name for x in a.segments if x.impressions > 0}
    if not b.segments or not a.segments or not names or ("all" in names and len(names) > 1) or (
            len(names) > 1 and not common):  # ни один сегмент не встречается в обоих окнах: другая разбивка
        out["reason"] = "segments_mismatch"
        return out
    out["ok"] = True
    out["before"], out["after"] = _sum(b), _sum(a)
    return out


def _reading_state(r: Reading | None) -> dict:
    if r is None:
        return {"ok": False, "reason": "not_collected", "error": False}
    if not (0 <= r.full_read <= r.full_scroll <= r.views) or (
            r.involved_seconds is not None and r.involved_seconds < 0):
        return {"ok": False, "reason": "read_counts_inconsistent", "error": True}
    for flag, code in ((not r.complete, "window_incomplete"), (r.sampled, "sampled"),
                       (r.markup_changed, "markup_changed")):
        if flag:
            return {"ok": False, "reason": code, "error": False}
    return {"ok": True, "reason": None, "error": False}


def _goals_state(g: Goals | None) -> dict:
    if g is None:
        return {"ok": False, "reason": "not_collected"}
    # визиты с целью считаются среди входов из поиска (доля goal_visits_per_entry), и у каждого такого визита есть
    # хотя бы одно срабатывание цели
    if any(v is not None and v < 0 for v in (g.entries, g.goal_visits, g.goal_reaches, g.accepted)) or (
            g.goal_visits is not None and (g.entries is not None and g.goal_visits > g.entries
                                           or g.goal_reaches is not None and g.goal_visits > g.goal_reaches)):
        return {"ok": False, "reason": "goal_counts_inconsistent", "error": True}
    if not g.complete:
        return {"ok": False, "reason": "window_incomplete"}
    if g.sampled:
        return {"ok": False, "reason": "sampled"}
    if g.entries is None or g.goal_visits is None:
        return {"ok": False, "reason": "not_collected"}
    if not g.goal_checked:
        return {"ok": False, "reason": "goal_not_checked"}
    return {"ok": True, "reason": None}


def _signals(inp: ArticleInput, search: list, reading: dict, goals: dict) -> dict:
    """Числа карточки по отдельности: поиск по системам, входы из поиска, визиты с целью, срабатывания целей,
    принятые обращения, чтение. Ничего не складывается в общий балл."""
    g, r = inp.goals, inp.reading
    out = {
        "search": [{"system": s["system"], "state": "ok" if s["ok"] else "error" if s["error"] else "no_data",
                    "reason": s["reason"], "reason_text": _reason_text(s["reason"]),
                    "before": s["before"], "after": s["after"]} for s in search],
        "goals": {"state": "ok" if goals["ok"] else "error" if goals.get("error") else "no_data",
                  "reason": goals["reason"],
                  "reason_text": _reason_text(goals["reason"]),
                  "entries_from_search": g.entries if g else None,
                  "goal_visits": g.goal_visits if g else None,
                  "goal_reaches": g.goal_reaches if g else None,
                  "accepted": g.accepted if g else None,
                  "goal_visits_per_entry": pct(g.goal_visits, g.entries) if g else None,
                  "note": NOT_A_LEAD},
        "reading": {"state": "ok" if reading["ok"] else "error" if reading["error"] else "no_data",
                    "reason": reading["reason"], "reason_text": _reason_text(reading["reason"]),
                    "views": r.views if r else None, "full_scroll": r.full_scroll if r else None,
                    "full_read": r.full_read if r else None},
    }
    if r is not None and not reading["error"]:
        out["reading"].update(
            scroll_of_views=pct(r.full_scroll, r.views),  # доскроллы от всех просмотров
            read_of_views=pct(r.full_read, r.views),  # дочтения от всех просмотров (считает Echo)
            read_of_scrolled=pct(r.full_read, r.full_scroll),  # дочтения среди долиставших (как в Метрике)
            seconds_per_view=(round(r.involved_seconds / r.views, 1)
                              if r.involved_seconds is not None and r.views > 0 else None))
    return out


def _reason_text(code: str | None) -> str | None:
    if code is None:
        return None
    return REASONS.get(code) or "источник недоступен (код %s)" % code


# ---------- правила ----------

def _ctr(s: Search) -> dict:
    """Ситуация 1 в одной системе: {"hit": bool, "reason": код, "gap", "conservative", "segments"}. Разрыв в кликах
    считается внутри каждого сегмента и суммируется (позиция и доля из сумм сегмента), фильтр консервативный: нижняя
    граница доли до минус верхняя после, взвешенная показами после (раздел 7 исследования)."""
    # сегменты без показов в обоих окнах не участвуют; сегмент без строки в одном окне это ноль показов
    before = {x.name: x for x in s.before.segments}
    after = {x.name: x for x in s.after.segments}
    names = sorted(k for k in set(before) | set(after)
                   if (before[k].impressions if k in before else 0) + (after[k].impressions if k in after else 0) > 0)
    before = {k: before.get(k, Segment(k, 0, 0, None)) for k in names}
    after = {k: after.get(k, Segment(k, 0, 0, None)) for k in names}
    merged = False
    large = [k for k in names if min(before[k].impressions, after[k].impressions) >= SEGMENT_MIN_IMPRESSIONS]
    if len(names) > 1 and len(large) < len(names):
        # Разрыв считается только по крупным сегментам (от SEGMENT_MIN_IMPRESSIONS показов в обоих окнах), каждый
        # отдельно; мелкие не учитываются. Любое сведение сегментов в один («прочие», «все») превращает смену их доли
        # при той же доле кликов в каждом в ложный разрыв (парадокс Симпсона) и усредняет сдвиг позиции.
        merged = True
        if not large:
            return {"hit": False, "reason": "small_sample", "merged": merged}
        before, after = {k: before[k] for k in large}, {k: after[k] for k in large}
    if any(before[k].impressions <= 0 or after[k].impressions <= 0 for k in before):
        return {"hit": False, "reason": "small_sample", "merged": merged}
    total_before = sum(x.impressions for x in before.values())
    total_after = sum(x.impressions for x in after.values())
    if total_before < CTR_MIN_IMPRESSIONS or total_after < CTR_MIN_IMPRESSIONS:
        return {"hit": False, "reason": "small_sample", "merged": merged}
    gap = conservative = 0.0
    for k in sorted(before):
        a, b = before[k], after[k]
        if a.position is None or b.position is None:
            return {"hit": False, "reason": "position_unknown", "merged": merged}
        if abs(b.position - a.position) > POSITION_SHIFT:
            return {"hit": False, "reason": "position_changed", "merged": merged}
        gap += b.impressions * a.clicks / a.impressions - b.clicks
        conservative += b.impressions * (wilson(a.clicks, a.impressions)[0] - wilson(b.clicks, b.impressions)[1])
    gap, conservative = round(gap, 1), round(conservative, 1)
    if gap < CTR_MIN_GAP or conservative <= 0:
        return {"hit": False, "reason": "gap_not_proven", "gap": gap, "conservative": conservative, "merged": merged}
    return {"hit": True, "reason": None, "gap": gap, "conservative": conservative, "segments": sorted(before),
            "merged": merged}


def rarely_opened(clicks: int, shows: int) -> bool:
    """Показов достаточно, а открывают меньше RARE_CTR процентов даже по верхней границе доли."""
    return shows >= CTR_MIN_IMPRESSIONS and wilson(clicks, shows)[1] * 100 < RARE_CTR


def _latest(s: Search) -> dict | None:
    """Ситуации 7 и 8: вывод по одному последнему окну. Прежнее окно не нужно (статья моложе двух окон, сбор начат
    недавно), нужен каждый день последнего. Только Яндекс: показов сайта за то же окно по Google правила не
    получают."""
    if s.system != "yandex" or s.after is None or not s.after.complete or not s.after.segments:
        return None
    if any(map(_bad_segment, s.after.segments)):
        return None
    now = _sum(s.after)
    basis = {"system": s.system, "kind": "search_window", "after": now}
    if now["impressions"] == 0:
        if s.site_shows_after is None or s.site_shows_after < SITE_SHOWS_MIN:
            return None  # сайт почти не показывают весь: дело не в статье
        return {"situation": "not_shown", "basis": basis}
    if now["position"] is not None and now["position"] <= RARE_POSITION and \
            rarely_opened(now["clicks"], now["impressions"]):
        return {"situation": "shown_not_opened", "basis": basis}
    return None


def _overlapping(s: Search) -> list:
    first, last = s.before.first, s.after.last
    return [u for u in s.updates or () if u.event_date <= last and (u.end_date or u.event_date) >= first]


def _drop(s: Search) -> dict | None:
    """Ситуация 5 в одной системе: падение кликов статьи на DROP_PCT и больше. None: падения нет или выборка мала."""
    was = sum(x.clicks for x in s.before.segments)
    now = sum(x.clicks for x in s.after.segments)
    if was < DROP_MIN_CLICKS or (was - now) * 100 < DROP_PCT * was:
        return None
    numbers = {"system": s.system, "kind": "search_drop", "clicks_before": was, "clicks_after": now,
               "pct": round((now - was) * 100 / was, 1)}
    if s.updates is None:
        return {"status": "observe", "reason": "updates_unknown", "numbers": numbers}
    found = _overlapping(s)
    if not found:
        return {"status": "observe", "reason": "drop_no_update", "numbers": numbers}
    numbers["updates"] = [u.id for u in found]
    if any(u.end_date is None or u.end_date + timedelta(days=SETTLE_DAYS) > s.after.last for u in found):
        return {"status": "observe", "reason": "update_in_progress", "numbers": numbers}
    # контроль: остальной сайт той же системы без самой статьи; статья больше половины кликов сайта или остаток
    # мал: контроля нет (иначе падение статьи на малом сайте выглядело бы как «падает весь сайт»)
    if s.site_clicks_before is None or s.site_clicks_after is None:
        return {"status": "observe", "reason": "no_control", "numbers": numbers}
    rest_before, rest_after = s.site_clicks_before - was, s.site_clicks_after - now
    if rest_after < 0 or rest_before < DROP_MIN_CLICKS or was * 100 > CONTROL_MAX_SHARE * s.site_clicks_before:
        return {"status": "observe", "reason": "no_control", "numbers": numbers}
    rest_pct = round((rest_after - rest_before) * 100 / rest_before, 1)
    numbers.update(rest_clicks_before=rest_before, rest_clicks_after=rest_after, rest_pct=rest_pct)
    if (rest_before - rest_after) * 100 >= GROUP_DROP_PCT * rest_before:
        return {"status": "keep", "reason": "group_drop", "numbers": numbers}
    return {"status": "technical", "action": "check_technical", "numbers": numbers}


def _card(inp: ArticleInput, status: str, *, situation=None, reason=None, action=None, basis=(), competing=None,
          limitations=(), signals=None) -> dict:
    card = {"rules_version": RULES_VERSION, "subject": inp.subject, "status": status, "status_text": STATUSES[status],
            "situation": situation, "situation_text": SITUATIONS.get(situation),
            "reason": _r(reason) if reason else None,
            "action": {"code": action, "text": ACTIONS[action]} if action else None,
            "competing": {"code": competing, "text": COMPETING[competing]} if competing else None,
            "basis": list(basis), "unchanged": UNCHANGED.get(action, []) if action else [],
            "evaluate": None, "limitations": [{"code": c, "text": LIMITATIONS[c]} for c in dict.fromkeys(limitations)],
            "signals": signals, "draft": None}
    if status == "recommendation":
        # оценка правки (#861): исходное окно отдельное от окна отбора, полные недели после фактической правки и
        # подтвержденного обновления в поиске, защитная величина; дату и контрольную страницу фиксирует человек
        card["evaluate"] = {"baseline": "separate_window", "full_weeks": 4,
                            "target": "clicks" if action == "retitle" else "goal_visits",
                            "guard": "goal_visits" if action == "retitle" else "clicks",
                            "text": "Зафиксировать отдельное исходное окно (не то, по которому статью выбрали), "
                                    "контрольную страницу и дату правки; сравнить полные недели после правки и "
                                    "подтверждения обновления в поиске"}
    return card


def decide(inp: ArticleInput) -> dict:
    """Карточка редактора одной статьи. Порядок: охват -> измерение -> возраст -> падение после обновления (5) ->
    доля кликов (1) -> читают без целевых визитов (4) -> редкое дочтение при целевых визитах (2) -> быстрый ответ (3)
    -> падение без обновления -> не показывают (7) -> показывают, но не открывают (8) -> мало данных (6) -> нет данных
    -> оснований нет. Первое сработавшее правило решает: одна карточка, одно решение."""
    cov = inp.coverage
    if cov.withdrawn:
        return _card(inp, "out_of_scope", reason="withdrawn")
    if not cov.attribution_ok:
        return _card(inp, "out_of_scope", reason="attribution_ambiguous")

    by_system = {}
    for s in inp.search:
        if s.system not in SYSTEMS or s.system in by_system:
            raise ValueError("system")
        by_system[s.system] = s
    search = [_search_state(by_system[k]) for k in SYSTEMS if k in by_system]
    reading, goals = _reading_state(inp.reading), _goals_state(inp.goals)
    signals = _signals(inp, search, reading, goals)
    card = lambda status, **kw: _card(inp, status, signals=signals, **kw)  # noqa: E731

    if reading["error"]:
        return card("technical", reason="read_counts_inconsistent", action="fix_measurement")
    broken = next((x for x in search if x["error"]), None)
    if broken is not None:
        return card("technical", reason="search_counts_inconsistent", action="fix_measurement",
                    basis=[{"system": broken["system"], "kind": "search_error"}])
    if goals.get("error"):
        return card("technical", reason="goal_counts_inconsistent", action="fix_measurement")
    if inp.goals is not None and inp.goals.form_broken:
        return card("technical", reason="form_broken", action="fix_form")
    if inp.age_days is None or inp.age_days < 0:
        return card("observe", reason="age_unknown")
    if inp.age_days < MIN_AGE_DAYS:
        return card("observe", reason="too_young")

    usable = [by_system[s["system"]] for s in search if s["ok"]]
    limitations = []
    for s in usable:
        if s.updates is None:
            limitations.append("updates_unknown")
        elif _overlapping(s):
            limitations.append("update_in_window")
        if [x.name for x in s.before.segments] == ["all"]:
            limitations.append("no_segments")
    if usable and len(usable) < len(SYSTEMS):
        limitations.append("other_system_no_data")

    # 5. падение после обновления поиска: идет до правила о заголовке, иначе общая динамика выдается за правку
    # Падение без подтвержденного обновления правило 5 не забирает: его решает правило о доле кликов, иначе остается
    # наблюдение. Системы идут по порядку SYSTEMS, первая с падением решает (вторая видна в signals).
    drops = [(s, d) for s in usable for d in [_drop(s)] if d is not None]
    unexplained = [d for _s, d in drops if d.get("reason") == "drop_no_update"]
    drops = [(s, d) for s, d in drops if d.get("reason") != "drop_no_update"]
    if drops:
        s, d = drops[0]
        if d["status"] == "technical":
            return card("technical", situation="drop_after_update", action=d["action"], basis=[d["numbers"]],
                        competing="drop_after_update", limitations=limitations)
        situation = "drop_after_update" if d["reason"] != "updates_unknown" else None
        return card(d["status"], situation=situation, reason=d["reason"], basis=[d["numbers"]],
                    competing="drop_after_update", limitations=limitations)

    # 1. доля кликов при той же позиции, отдельно в каждой системе
    ctr_hits, ctr_misses = [], []
    for s in usable:
        res = _ctr(s)
        (ctr_hits if res["hit"] else ctr_misses).append((s, res))
    if any(res.get("merged") for _s, res in ctr_hits + ctr_misses):
        limitations.append("segments_merged")
    if ctr_hits:
        basis = [{"system": s.system, "kind": "ctr_gap", "gap_clicks": res["gap"],
                  "gap_conservative": res["conservative"], "segments": res["segments"], "before": _sum(s.before),
                  "after": _sum(s.after)} for s, res in ctr_hits]
        return card("recommendation", situation="ctr_drop", action="retitle", basis=basis, competing="ctr_drop",
                     limitations=limitations)

    read_ok = reading["ok"] and inp.reading.views >= READ_MIN_VIEWS
    read_share = pct(inp.reading.full_read, inp.reading.views) if reading["ok"] else None
    read_basis = {"kind": "reading", "views": inp.reading.views if inp.reading else None, "read_of_views": read_share}

    # 4. читают хорошо, целевых визитов нет
    if read_ok and read_share >= READ_GOOD and inp.goals is not None and inp.goals.goal_visits == 0:
        if not goals["ok"]:
            return card("no_data", situation="reads_no_leads", reason=goals["reason"], basis=[read_basis])
        g = inp.goals
        basis = [read_basis, {"kind": "goals", "entries_from_search": g.entries, "goal_visits": g.goal_visits}]
        if g.entries < ENTRIES_MIN:
            return card("observe", situation="reads_no_leads", reason="small_sample", basis=basis)
        if inp.purpose in COMMERCIAL:
            return card("recommendation", situation="reads_no_leads", action="add_service_link", basis=basis,
                        competing="reads_no_leads", limitations=limitations)
        if inp.purpose in INFORMATIONAL:
            return card("keep", situation="reads_no_leads", reason="info_ok", basis=basis, competing="reads_no_leads")
        return card("no_data", situation="reads_no_leads", reason="purpose_unknown", basis=basis)

    # 2. дочитывают редко, целевых визитов достаточно: оставить
    if read_ok and read_share < READ_LOW and goals["ok"] and inp.goals.goal_visits >= GOALS_ENOUGH:
        return card("keep", situation="low_read_leads_ok", reason="leads_ok", competing="low_read_leads_ok",
                    basis=[read_basis, {"kind": "goals", "entries_from_search": inp.goals.entries,
                                        "goal_visits": inp.goals.goal_visits}])

    # 3. короткая статья сразу отвечает: оставить (задачи «удлинить» нет)
    if inp.answer_first and read_ok and read_share < READ_LOW:
        return card("keep", situation="quick_answer", reason="quick_answer_ok", competing="quick_answer",
                    basis=[read_basis])

    if unexplained:
        return card("observe", reason="drop_no_update", basis=[unexplained[0]["numbers"]], limitations=limitations)

    # 7 и 8. одно последнее окно: поиск статью не показывает или показывает, а люди не открывают
    latest = [x for s in search if not s["error"] for x in [_latest(by_system[s["system"]])] if x is not None]
    for situation, status, action in (("not_shown", "technical", "check_technical"),
                                      ("shown_not_opened", "recommendation", "retitle")):
        found = [x["basis"] for x in latest if x["situation"] == situation]
        if found:
            return card(status, situation=situation, action=action, basis=found, competing=situation,
                        limitations=limitations)

    # 6. мало данных: есть надежный источник, но объема не хватает ни для одного правила
    small = [res for _s, res in ctr_misses if res["reason"] == "small_sample"]
    if (reading["ok"] and not read_ok) or (small and len(small) == len(ctr_misses) and not read_ok):
        return card("observe", situation="little_data", reason="small_sample", limitations=limitations)
    if not usable and not reading["ok"]:  # одни визиты и цели не основание для «оставить как есть»
        first = next((s["reason"] for s in search if s["reason"]), None) or reading["reason"] or goals["reason"]
        return card("no_data", reason=first if first in REASONS else "not_collected")
    other = next((res["reason"] for _s, res in ctr_misses if res["reason"] in (
        "position_changed", "position_unknown", "gap_not_proven", "segments_mismatch")), None)
    if other in ("gap_not_proven", "position_unknown"):
        return card("observe", reason=other, limitations=limitations)
    return card("keep", reason="no_basis", limitations=limitations)


# ---------- примеры на вымышленных данных (экран админки и приемка правил) ----------

def _w(first: date, shows: int, clicks: int, position: float | None, complete: bool = True, name: str = "all",
       days: int = 28) -> Window:
    return Window(first, first + timedelta(days=days - 1), complete, (Segment(name, shows, clicks, position),))


def _pair(system: str, before: tuple, after: tuple, **kw) -> Search:
    start = date(2026, 10, 1)
    return Search(system, _w(start, *before), _w(start + timedelta(days=28), *after), **kw)


EXAMPLE_UPDATE = Update("synthetic-core-update", date(2026, 10, 30), date(2026, 11, 3))
EXAMPLES = (
    ("ctr_drop", "Доля кликов упала при той же позиции (Яндекс)",
     ArticleInput("example-ctr", 90, purpose="обучение",
                  search=(_pair("yandex", (1000, 100, 3.0), (1000, 30, 3.0)), _pair("google", (150, 9, 4.0),
                                                                                       (160, 8, 4.1))))),
    ("low_read_leads_ok", "Дочитывают редко, целевых визитов достаточно",
     ArticleInput("example-leads", 120, purpose="покупка", reading=Reading(400, 80, 30, 24000),
                  goals=Goals(entries=300, goal_visits=12, goal_reaches=15, goal_checked=True))),
    ("quick_answer", "Короткая статья сразу отвечает",
     ArticleInput("example-quick", 60, purpose="обучение", answer_first=True, reading=Reading(500, 120, 40, 9000))),
    ("reads_no_leads", "Читают, но целевых визитов нет (коммерческая статья)",
     ArticleInput("example-reads", 75, purpose="покупка", reading=Reading(300, 160, 120, 54000),
                  goals=Goals(entries=180, goal_visits=0, goal_reaches=0, goal_checked=True))),
    ("drop_after_update", "Падение после обновления поиска, сайт стоит",
     ArticleInput("example-update", 200, search=(_pair("google", (2000, 120, 5.0), (1900, 60, 7.5),
                                                         site_clicks_before=3000, site_clicks_after=2900,
                                                         updates=(EXAMPLE_UPDATE,)),))),
    ("not_shown", "Яндекс месяц не показывает статью, а сайт показывает",
     ArticleInput("example-hidden", 90, search=(_pair("yandex", (0, 0, None), (0, 0, None), site_shows_after=5000),))),
    ("shown_not_opened", "Яндекс показывает на первой странице, но не открывают",
     ArticleInput("example-unopened", 90, search=(_pair("yandex", (600, 2, 6.0), (600, 2, 6.0),
                                                        site_shows_after=5000),))),
    ("little_data", "Мало данных",
     ArticleInput("example-small", 45, search=(_pair("yandex", (60, 3, 9.0), (70, 1, 9.2)),),
                  reading=Reading(30, 10, 4, 1200))),
    ("not_in_collection", "201-я статья: Google вне сбора, других чисел нет",
     ArticleInput("example-201", 90, search=(Search("google", None, None, reason="not_in_collection"),))),
    ("window_incomplete", "Неполный день в окне",
     ArticleInput("example-partial", 90, search=(_pair("yandex", (1000, 100, 3.0), (1000, 30, 3.0, False)),))),
)


def examples() -> list[dict]:
    """Карточки на вымышленных данных: показывают правила, к клиентам отношения не имеют."""
    return [{"key": key, "title": title, "card": decide(inp)} for key, title, inp in EXAMPLES]
