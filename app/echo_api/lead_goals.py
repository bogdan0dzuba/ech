"""Цели Метрики, которые считаются заявками (Issue #603, B14.7, решение 138 предв., миграция 0051; Issue #2005,
миграция 0191).

Раньше сборщик Метрики складывал достижения всех целей счетчика в одно число «достижения целей»: это не заявки (в целях
бывают клики по телефону, прокрутка, просмотр страницы). Теперь заявки это только выбранные цели: их отмечает человек, а
если он не выбирал, сервер. Правила:
- выбор хранится в `site.lead_goal_ids` вместе со счетчиком `site.lead_goals_counter`, для которого он сделан; он
  действует, только пока счетчик тот же (`chosen`): смена или снятие счетчика сбрасывает выбор в той же транзакции
  (`reset_on_counter_change`), а чтение еще раз сверяет номера, так что выбор одного счетчика не применяется к другому;
- ничего не выбрано (NULL, пустой список, чужой счетчик) = «цели заявок не выбраны»: числа заявок нет (None), это не
  сумма всех целей и не ноль;
- число заявок, записанное сборщиком, несет отпечаток набора целей (`fingerprint`, показатель `leads_set` в
  `site_metric`): после смены выбора число прежнего набора кабинет не показывает до следующего сбора, даже если сбор шел
  в момент смены выбора;
- не больше MAX_CHOSEN целей: так одного запроса отчета Метрики хватает для визитов и заявок;
- человек цели не выбирал: сборщик сам берет однозначные (`pick`, Issue #2005) и пересматривает свой набор при каждом
  сборе; `site.lead_goals_auto` хранит отпечаток взятого набора или причину, почему брать нечего. Выбор человека, в том
  числе намеренно пустой (пустой список с номером счетчика), сервер не меняет (`open_to_auto`).
Номера целей это числа Метрики, не данные клиента; в журналы идет только их число.
"""
import hashlib

MAX_CHOSEN = 19  # целей в выборе: METRIKA_MAX_METRICS (20) минус визиты, один запрос отчета на все цели

# состояния выбора (`state`): кто выбрал цели или почему их нет
HUMAN, AUTO, DECLINED = "human", "auto", "declined"  # человек, сервер, человек намеренно оставил пусто
NO_GOALS, UNCLEAR = "no_goals", "unclear"  # сервер смотрел: целей нет; есть, но однозначных нет или их больше предела

# Типы целей Метрики, которые однозначно значат обращение, по одному действию в строке. Внутри действия берется первый
# найденный тип: отправку одной формы Метрика засчитывает и целью contact_data_sent, и целью form, а целевой звонок
# (conditional_call) это часть всех звонков (call), вместе они посчитали бы обращение дважды. Клик по номеру (phone) и
# почте (email), заполнение полей без отправки (contact_data), события сайта (action: смысл знает только человек),
# просмотры, время и скачивания сюда не входят.
LEAD_ACTIONS = (("contact_data_sent", "form"), ("messenger",), ("call", "conditional_call"))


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
    """Записать выбор человека для текущего счетчика сайта. Пустой список это тоже выбор: заявки не считаются, и сервер
    цели сам не берет. Транзакцию фиксирует вызывающий."""
    site.lead_goals_auto = None
    if not site.metrika_counter_id:
        site.lead_goal_ids, site.lead_goals_counter = None, None
    else:
        site.lead_goal_ids, site.lead_goals_counter = list(ids), site.metrika_counter_id


def state(site) -> str | None:
    """Кто выбрал цели текущего счетчика (HUMAN, AUTO) или почему их нет (DECLINED, NO_GOALS, UNCLEAR). None: счетчика
    нет или его цели еще никто не смотрел. Набор считается взятым сервером, только если отпечаток в lead_goals_auto от
    него же: прежний код (откат релиза) этой колонки не знает, и записанный им выбор человека остается выбором."""
    if site is None or not site.metrika_counter_id or site.lead_goals_counter != site.metrika_counter_id:
        return None
    ids = chosen(site)
    if ids:
        return AUTO if site.lead_goals_auto == str(fingerprint(ids)) else HUMAN
    return site.lead_goals_auto if site.lead_goals_auto in (NO_GOALS, UNCLEAR) else DECLINED


def open_to_auto(site) -> bool:
    """Цели этого счетчика выбирает сервер: человек их не выбирал и от них не отказывался."""
    return bool(site is not None and site.metrika_counter_id) and state(site) not in (HUMAN, DECLINED)


def active(goals: list[dict]) -> list[dict]:
    """Работающие цели: цель из архива новых чисел не дает."""
    return [g for g in goals if g.get("status") in (None, "", "Active")]


def pick(goals: list[dict]) -> tuple[list[int], str | None]:
    """Однозначные цели-заявки из списка целей счетчика (YandexApi.metrika_goals): (номера, None) или ([], причина).
    Одно действие это одна цель, чтобы обращение не посчиталось дважды (`_one_per_action`)."""
    goals = active(goals)
    if not goals:
        return [], NO_GOALS
    out = []
    for types in LEAD_ACTIONS:
        same = next((found for t in types if (found := [g for g in goals if g.get("type") == t])), [])
        out += _one_per_action(same)
    ids = normalize(sorted(set(out))[:MAX_CHOSEN + 1])  # больше предела: неполную сумму за заявки не выдаем
    return (ids, None) if ids else ([], UNCLEAR)


def _one_per_action(goals: list[dict]) -> list[int]:
    """Цели одного типа без повторов. Автоматическая цель Метрики, цель без условий и «любой мессенджер» охватывают все
    остальные того же типа: берется одна. Иначе по одной цели на каждое условие (свой мессенджер, своя форма). Звонок
    всегда один: первым идет «Звонок» (все звонки, а не только уникальные), дальше меньший номер."""
    goals = sorted(goals, key=lambda g: (str(g.get("name") or "").strip().casefold() != "звонок", g["id"]))
    wide = [g for g in goals if g.get("source") == "auto" or g.get("type") in LEAD_ACTIONS[2] or not g.get("targets")
            or "messenger:all_messengers" in g["targets"]]
    if wide:
        return [wide[0]["id"]]
    by_target: dict[tuple, int] = {}
    for g in goals:
        by_target.setdefault(tuple(g["targets"]), g["id"])
    return list(by_target.values())


def refresh_auto(site, goals: list[dict]) -> bool:
    """Записать набор сервера по живому списку целей счетчика (вызывать, только если open_to_auto). Набор меняется,
    когда в счетчике появилась или пропала подходящая цель. Истина, если запись изменилась."""
    ids, why = pick(goals)
    before = (chosen(site), state(site))
    site.lead_goal_ids, site.lead_goals_counter = ids or None, site.metrika_counter_id
    site.lead_goals_auto = why or str(fingerprint(ids))
    return before != (ids, state(site))


def reset_on_counter_change(site, new_counter: int | None) -> bool:
    """Сайт получает счетчик new_counter: выбор прежнего счетчика сбрасывается. Истина, если что-то сбросили."""
    if site.lead_goals_counter is not None and site.lead_goals_counter != new_counter:
        site.lead_goal_ids, site.lead_goals_counter, site.lead_goals_auto = None, None, None
        return True
    return False
