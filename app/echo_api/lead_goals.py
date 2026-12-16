"""Цели Метрики, которые клиент считает заявками (Issue #603, B14.7, решение 138 предв., миграция 0051).

Раньше сборщик Метрики складывал достижения всех целей счетчика в одно число «достижения целей»: это не заявки (в целях
бывают клики по телефону, прокрутка, просмотр страницы). Теперь клиент отмечает, какие цели считать заявками, а сборщик
считает только их. Правила:
- выбор хранится в `site.lead_goal_ids` вместе со счетчиком `site.lead_goals_counter`, для которого он сделан; он
  действует, только пока счетчик тот же (`chosen`): смена или снятие счетчика сбрасывает выбор в той же транзакции
  (`reset_on_counter_change`), а чтение еще раз сверяет номера, так что выбор одного счетчика не применяется к другому;
- ничего не выбрано (NULL, пустой список, чужой счетчик) = «цели заявок не выбраны»: числа заявок нет (None), это не
  сумма всех целей и не ноль;
- число заявок, записанное сборщиком, несет отпечаток набора целей (`fingerprint`, показатель `leads_set` в
  `site_metric`): после смены выбора число прежнего набора кабинет не показывает до следующего сбора, даже если сбор шел
  в момент смены выбора;
- не больше MAX_CHOSEN целей: так одного запроса отчета Метрики хватает для визитов и заявок.
Номера целей это числа Метрики, не данные клиента; в журналы идет только их число.
"""
import hashlib

MAX_CHOSEN = 19  # целей в выборе: METRIKA_MAX_METRICS (20) минус визиты, один запрос отчета на все цели
FINGERPRINT_MAX = 2**32  # отпечаток помещается в предел показателя leads_set каталога site_health


def normalize(ids) -> list[int] | None:
    """Список номеров целей без повторов, по возрастанию; None, если в нем не положительные целые, он длиннее предела
    или это не список. Пустой список допустим: «ничего не отмечено»."""
    if not isinstance(ids, list | tuple) or len(ids) > MAX_CHOSEN * 2:
        return None
    out = set()
    for v in ids:
        if isinstance(v, bool):
            return None
        if isinstance(v, str):
            if not v.isascii() or not v.isdigit() or len(v) > 18:
                return None
            v = int(v)
        if not isinstance(v, int) or not 0 < v < 10**18:
            return None
        out.add(v)
    if len(out) > MAX_CHOSEN:
        return None
    return sorted(out)


def chosen(site) -> list[int]:
    """Выбранные цели-заявки для ТЕКУЩЕГО счетчика сайта; пусто = не выбраны (в том числе выбор сделан для другого
    счетчика или хранится что-то непонятное)."""
    if site is None or not site.metrika_counter_id or site.lead_goals_counter != site.metrika_counter_id:
        return []
    return normalize(site.lead_goal_ids) or []


def fingerprint(ids: list[int]) -> int | None:
    """Отпечаток набора целей (целое меньше 2**32) или None для пустого набора. Две разные выборки дают разные числа
    с вероятностью 1 - 2**-32; это защита от показа числа прежнего набора, не секрет."""
    ids = normalize(list(ids))
    if not ids:
        return None
    digest = hashlib.sha256(("lead-goals:" + ",".join(str(i) for i in ids)).encode()).digest()
    return int.from_bytes(digest[:4], "big")


def save(site, ids: list[int]) -> None:
    """Записать выбор для текущего счетчика сайта (пустой список = не выбраны). Транзакцию фиксирует вызывающий."""
    if not ids or not site.metrika_counter_id:
        site.lead_goal_ids, site.lead_goals_counter = None, None
    else:
        site.lead_goal_ids, site.lead_goals_counter = list(ids), site.metrika_counter_id


def reset_on_counter_change(site, new_counter: int | None) -> bool:
    """Сайт получает счетчик new_counter: выбор прежнего счетчика сбрасывается. Истина, если что-то сбросили."""
    if site.lead_goals_counter is not None and site.lead_goals_counter != new_counter:
        site.lead_goal_ids, site.lead_goals_counter = None, None
        return True
    return False
