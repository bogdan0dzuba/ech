#!/usr/bin/env python3
"""Оценка разделов «== копии», «== сторож» и «== запас» из вывода `echo-ctl status` (stdin). Только стандартная библиотека.

Используется сценарием backup-watch.yml и руками: `echo-ctl status | python3 -I scripts/check_backup_status.py`.
Код выхода: 0 все проверки прошли; 1 есть сбой; 2 нет данных (раздела «копии» нет, вывод пуст или не тот).
Правило честности: нет данных = «нет данных», а не «все хорошо». Значения секретов и идентифицирующие данные не нужны
и не печатаются: на входе только отметки времени, признаки, метка комплекта и сумма манифеста.
"""
import re
import sys
import time

MAX_AGE_H = 8  # копия каждые 3 часа; тот же предел в echo-backup, echo-watch и server-verify
DRILL_MAX_DAYS = 9  # проверка восстановления боевой копии идет раз в неделю (backup-drill.yml): неделя и два дня запаса
WATCH_MAX_MIN = 45  # сторож ходит раз в 10 минут, один проход не дольше 15 (echo-watch.service)
# Пороги роста (Issue #2050, что делать у каждого: docs/BACKUP.md, «Запас сервера»). Это заранее, а не сбой: код выхода не меняют
ROOM = (("db-mb", 1000, "база, МБ"), ("pictures-mb", 500, "картинки в базе, МБ"), ("connections", 70, "соединения базы"))
CHANNEL_MAX_H = 3  # Telegram спрашивается каждый проход: один сбой связи не тревога


def parse(text, section="копии"):
    """Раздел «== <section>»: строки `имя: значение` до следующего «== »."""
    out, inside = {}, False
    for line in text.splitlines():
        if line.startswith("== "):
            inside = line.startswith("== " + section)
            continue
        if not inside:
            continue
        m = re.match(r"^([a-z-]+): (.*)$", line.strip())
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out


def epoch(value):
    m = re.match(r"^(\d{9,11})(\s|$)", value or "")
    return int(m.group(1)) if m else None


def iso_epoch(value):
    """Отметка вида 2026-12-09T14:56:00Z (restore-verified, key-confirmed) -> epoch или None."""
    m = re.match(r"^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)Z", value or "")
    if not m:
        return None
    import calendar
    return calendar.timegm(tuple(int(x) for x in m.groups()) + (0, 0, 0))


def evaluate(text, now=None):
    now = int(time.time()) if now is None else now
    d = parse(text)
    if not d:
        return 2, ["нет данных: в выводе нет раздела «копии»"]
    msgs, bad = [], 0

    def fail(m):
        nonlocal bad
        bad += 1
        msgs.append("СБОЙ: " + m)

    for key, title in (("last-ok", "последняя копия на сервере"), ("remote-ok", "проверка копии в хранилище")):
        v = d.get(key)
        t = epoch(v)
        if v is None or v == "нет" or t is None:
            fail(f"{title}: нет отметки")
        elif now - t > MAX_AGE_H * 3600:
            fail(f"{title}: старше {MAX_AGE_H} ч ({(now - t) // 3600} ч)")
        elif t > now + 600:
            fail(f"{title}: отметка из будущего")
        else:
            msgs.append(f"ok: {title}: {(now - t) // 3600} ч назад")
    # Внешний след сумм (Issue #410): журнал запуска хранит их вне сервера, при восстановлении с ними сверяют манифест (docs/BACKUP.md)
    m = re.search(r" set=(\d{8}T\d{6}Z) manifest_sha256=([0-9a-f]{64})$", d.get("last-ok") or "")
    if m:
        msgs.append(f"след: последний комплект {m.group(1)}, manifest_sha256={m.group(2)}")
    else:
        msgs.append("заметка: в отметке последней копии нет метки комплекта и суммы манифеста: внешнего следа за этот день нет")
    nodata = 0
    for key, title in (("restore-verified", "проверка восстановления"), ("key-confirmed", "подтверждение ключа age")):
        v = d.get(key)
        if v is None or v == "нет" or iso_epoch(v) is None:
            fail(f"{title}: нет отметки")
        elif "(для текущего ключа: нет)" in v:
            fail(f"{title}: отметка относится к прежнему ключу age (gate откажет миграциям): нужен selftest и подтверждение ключа")
        elif "(для текущего ключа: да)" in v:
            msgs.append(f"ok: {title}: есть, для текущего ключа")
        else:
            # закрыто по умолчанию: старый echo-ctl признака не печатает, и без него нельзя утверждать, что отметка для текущего ключа
            nodata += 1
            msgs.append(f"нет данных: {title}: на сервере echo-ctl без признака «для текущего ключа» (нужно системное обновление)")
    timer = d.get("timer")
    if timer == "active":
        msgs.append("ok: таймер копий active")
    else:
        fail(f"таймер копий не active ({timer or 'нет данных'})")
    # Проверка восстановления боевой копии (решение 75): включается владельцем; пока выключена, это заметка, а не сбой
    dk = d.get("drill-key")
    if d.get("drill-db") == "есть":
        fail("на сервере осталась база echo_drill (копия боевых данных): проверка еще идет или не удалила ее")
    if dk == "рассогласован":
        fail("ключ проверки восстановления и строка в настройках копий рассогласованы: проверка выключилась молча (drill-init вернет строку, drill-off уничтожит ключ)")
    elif dk == "да":
        ok_t, fail_t = iso_epoch(d.get("drill-ok")), iso_epoch(d.get("drill-fail"))
        if fail_t is not None and (ok_t is None or fail_t >= ok_t):
            fail("последняя проверка восстановления боевой копии не прошла (" + d["drill-fail"].replace("\n", " ")[:80] + ")")
        elif ok_t is None:
            fail("проверка восстановления боевой копии включена, но ни разу не проходила (нужен запуск backup-drill)")
        elif now - ok_t > DRILL_MAX_DAYS * 86400:
            fail(f"проверка восстановления боевой копии старше {DRILL_MAX_DAYS} суток ({(now - ok_t) // 86400} сут)")
        elif ok_t > now + 600:
            fail("проверка восстановления боевой копии: отметка из будущего")
        else:
            msgs.append(f"ok: проверка восстановления боевой копии: {(now - ok_t) // 86400} сут назад")
    elif dk == "нет":
        msgs.append("заметка: проверка восстановления боевой копии на сервере не включена (решение 75); есть только selftest на пробной базе")
    else:
        msgs.append("заметка: нет данных о проверке восстановления боевой копии (на сервере echo-ctl без drill-key)")
    # Защита от удаления (решение 22): пока владелец не решил, это заметка, а не сбой; ее видно в каждом отчете
    prot = d.get("protect")
    if prot is None or prot == "нет":
        msgs.append("заметка: защита копий от удаления не проверялась (Запуск API, действие backup-protect)")
    else:
        m = re.search(r"\blevel=(full|partial|none|nodata)\b", prot)
        if m and m.group(1) == "full":
            msgs.append("ok: блокировка объектов COMPLIANCE со сроком по умолчанию")
        else:
            lvl = {"partial": "частичная", "none": "нет", "nodata": "нет данных"}.get(m.group(1) if m else "", "нет данных")
            msgs.append(f"заметка: полной защиты от удаления нет (уровень: {lvl}), решение 22")
    for m in watch(parse(text, "сторож"), now):
        if m.startswith("СБОЙ: "):
            bad += 1
        msgs.append(m)
    msgs += room(parse(text, "запас"))
    return (1 if bad else (2 if nodata else 0)), msgs


def room(d):
    """Сколько места до порогов роста. «ПОРОГ:» backup-watch.yml превращает в отдельную задачу."""
    if not d:
        return ["заметка: на сервере echo-ctl без раздела «запас»"]
    out = []
    for key, limit, title in ROOM:
        if not re.match(r"^\d{1,9}$", d.get(key) or ""):
            out.append(f"заметка: запас сервера: {title}: нет данных")
        elif int(d[key]) >= limit:
            out.append(f"ПОРОГ: {title}: {d[key]}, порог {limit}")
        else:
            out.append(f"ok: {title}: {d[key]}, порог {limit}")
    return out


def watch(d, now):
    """Сторож сервера (Issue #2048): ходит ли он и доходят ли его сообщения. Другого канала, кроме Telegram, у него нет."""
    if not d:
        return ["заметка: на сервере echo-ctl без раздела «сторож»"]
    if d.get("timer") == "disabled":
        return ["заметка: сторож сервера выключен намеренно: о сбоях сервера команде никто не пишет"]
    at = epoch(d.get("last-pass"))
    if at is None:
        return ["СБОЙ: сторож сервера: записи о проходе нет"]
    if now - at > WATCH_MAX_MIN * 60:
        return [f"СБОЙ: сторож сервера молчит: последний проход {(now - at) // 60} мин назад"]
    if at > now + 600:
        return ["СБОЙ: сторож сервера: отметка прохода из будущего"]
    def count(name):
        return int(d[name]) if re.match(r"^\d{1,4}$", d.get(name) or "") else None
    out = [f"ok: сторож сервера: проход {(now - at) // 60} мин назад"]
    unsent, still = count("unsent"), count("open")
    if unsent is None or still is None:
        return ["СБОЙ: сторож сервера: итог прохода не разобран"]
    if unsent:
        out.append(f"СБОЙ: сторож сервера: не ушло сообщений в Telegram: {unsent}, команда о беде не знает")
    if still:
        out.append(f"заметка: сторож сервера: сейчас держится бед: {still}, подробности в чате команды")
    sure = epoch(d.get("channel-ok"))
    if sure is None:
        out.append("СБОЙ: сторож сервера: Telegram ни разу не подтвердил бота и чат оповещений")
    elif now - sure > CHANNEL_MAX_H * 3600:
        out.append(f"СБОЙ: сторож сервера: Telegram не подтверждает бота и чат оповещений {(now - sure) // 3600} ч")
    return out


def main():
    code, msgs = evaluate(sys.stdin.read())
    for m in msgs:
        print(m)
    print({0: "ИТОГ: все в порядке", 1: "ИТОГ: есть сбой", 2: "ИТОГ: нет данных"}[code])
    return code


if __name__ == "__main__":
    sys.exit(main())
