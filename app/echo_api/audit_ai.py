"""Каркас проверки «упоминают ли сайт нейросети» для бесплатного аудита (Issue 201). ПЛАТНЫЙ РЕЖИМ ВЫКЛЮЧЕН.

Сервер вызывает модель, только когда клиент просит переделать черновик (решение 1929), аудит этого не делает. Этот модуль задает только форму будущей проверки и защиту:
фиксированная панель вопросов с версией, замер с датой, системой и версией, лимиты расходов, правило «вывод по одному
ответу не делаем» (AGENTS.md, «Отчеты клиентам»). Настоящего клиента модели здесь нет: `PaidClient.ask` всегда
отказывает, поэтому ни одного платного запроса сделать нельзя, какие бы настройки ни стояли. Подключение routerai.ru,
сумма расходов и включение требуют отдельного решения владельца (docs/AUDIT-AI.md, проект решения), которого пока нет.
Модуль нигде не подключен к отчету: заглушка `ai_mentions` в `audit_checks.PENDING` остается со статусом «готовится».
Сети, базы и секретов в модуле нет; персональные данные в запросы к моделям не попадают (только имя сайта).
"""
from datetime import UTC, datetime

from echo_api.domain_names import (  # noqa: F401 - прежние имена модуля (решение 141, Issue #659)
    ascii_domain,
    display_domain,
    find_mention,
)

PANEL_VERSION = "2026-12-2"
LOCALE = "ru"  # язык и страна панели: панели на других языках и странах не смешиваются (AGENTS.md, «Отчеты клиентам»)
MODE_OFF, MODE_FAKE = "off", "fake"  # fake только для тестов с поддельным клиентом; платного режима в коде нет
MIN_ANSWERED = 6  # меньше ответов: вывода нет («малая выборка»)
# Фиксированная панель: формулировки не меняются между замерами (версия PANEL_VERSION меняется вместе с текстом).
PANEL = (
    "Что вы знаете о сайте {domain}?",
    "Можно ли доверять сайту {domain}? Что о нем известно?",
    "Чем занимается компания с сайтом {domain}?",
    "Какие есть отзывы о компании с сайтом {domain}?",
    "Назовите источники, где упоминается {domain}.",
    "Стоит ли обращаться в компанию с сайтом {domain}?",
    "Дайте краткую справку о компании с сайтом {domain} со ссылками.",
    "Какие услуги или товары предлагает {domain}?",
)


class PaidModeDisabled(Exception):
    """Платные запросы к моделям выключены: решения владельца о расходах нет."""


class BudgetExceeded(Exception):
    """Лимит расходов на отчет или на сутки исчерпан или не задан (по умолчанию ноль)."""


class PaidClient:
    """Место будущего клиента routerai.ru. Сейчас любой вызов отказывает: платных запросов нет."""

    system, version = "routerai.ru", None

    def ask(self, question: str) -> dict:
        raise PaidModeDisabled("платные запросы к моделям выключены (решение владельца о расходах не принято)")


def mode(value) -> str:
    """Режим из настройки: только off или fake (тесты). Любое другое значение, в том числе «on», это off."""
    return MODE_FAKE if value == MODE_FAKE else MODE_OFF


def questions(domain: str) -> list[str]:
    """Панель с подставленным именем сайта. В запрос к модели попадает только домен (проверен строго)."""
    shown = display_domain(domain)
    return [q.format(domain=shown) for q in PANEL]


def estimate_kopeks(price_per_question_kop: int, n: int = len(PANEL)) -> int:
    return max(0, int(price_per_question_kop)) * n


class Budget:
    """Лимиты в копейках: на один отчет и на сутки. Ноль (по умолчанию) это «расходов нет»: запрос запрещен."""

    def __init__(self, per_report_kop: int = 0, per_day_kop: int = 0, spent_today_kop: int = 0):
        for v in (per_report_kop, per_day_kop, spent_today_kop):
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                raise ValueError("лимиты и расход это неотрицательные целые копейки")
        self.per_report, self.per_day, self.spent_today = per_report_kop, per_day_kop, spent_today_kop

    def reserve(self, cost_kop: int) -> None:
        if cost_kop <= 0 or self.per_report < cost_kop or self.per_day - self.spent_today < cost_kop:
            raise BudgetExceeded("лимит расходов не позволяет замер")
        self.spent_today += cost_kop


def measure(domain: str, client, budget: Budget, price_per_question_kop: int, setting, now=None) -> dict:
    """Замер по панели. Платный режим: setting должен быть fake (тесты); `off` и платный клиент отказывают до запроса.
    Результат хранит только флаги (упомянут, есть ссылка) и агрегат, не тексты ответов. Вывод только при достаточной
    выборке; ответ по одному вопросу ничего не значит и в вывод не выносится."""
    if mode(setting) == MODE_OFF:
        raise PaidModeDisabled("режим off")
    qs = questions(domain)
    budget.reserve(estimate_kopeks(price_per_question_kop, len(qs)))  # весь расход резервируется до первого запроса
    at = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = []
    for q in qs:
        try:
            answer = client.ask(q)
            mentioned, linked = find_mention(str(answer.get("text") or "")[:20000], domain)
            rows.append({"mentioned": mentioned, "linked": linked})
        except PaidModeDisabled:
            raise
        except Exception:  # noqa: BLE001 - сбой одного ответа это «нет данных» по вопросу, не отказ замера
            rows.append(None)
    got = [r for r in rows if r is not None]
    out = {"panel_version": PANEL_VERSION, "locale": LOCALE, "asked_at": at, "system": getattr(client, "system", None),
           "model_version": getattr(client, "version", None), "questions": len(qs), "answered": len(got),
           "mentioned": None, "linked": None, "conclusion": None}  # при малой выборке счетчиков нет: «нет данных»
    if len(got) < MIN_ANSWERED:
        out["note"] = "Малая выборка (%d ответов из %d): вывода нет" % (len(got), len(qs))
    else:
        out["mentioned"] = sum(1 for r in got if r["mentioned"])
        out["linked"] = sum(1 for r in got if r["linked"])
        out["conclusion"] = {"mention_share": round(out["mentioned"] / len(got), 2), "answers": len(got)}
        out["note"] = "Доля ответов с упоминанием сайта в этой системе на эту дату; не позиция и не обещание"
    return out
