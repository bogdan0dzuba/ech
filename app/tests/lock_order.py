"""Встречный порядок блокировок: подсказка автору до приемки (docs/CI-SPEED.md, 23.12.2026).

Включает scripts/dev_check.py (ECHO_TEST_LOCK_ORDER=файл отчета), CI не использует. Во время обычных тестов записывает,
в каком порядке каждая транзакция сервера берет строки таблиц и advisory-блокировки. Если одна берет A, потом B, а
другая B, потом A в несовместимых режимах и общей блокировки перед ними нет, при совпадении во времени PostgreSQL
отменит одну из них: ответ 500. Гонку тесты не устраивают, достаточно, чтобы они прошли оба пути по отдельности.

Это подсказка, а не доказательство: строки у транзакций могут быть разные (ложная тревога), вложенный SELECT, CTE,
внешние ключи при DELETE, pg_try_advisory и усиление блокировки одной и той же строки не разбираются (пропуск).
Вторую правку одной строки в той же транзакции база проверяет по всем ее ссылкам, подсказка только по измененным
(пропуск: так чтение банка берет клиента операции, Issue #2134).
Порядок, который сложил сам тест, вызвав подряд две функции сервера в одной транзакции, не считается: на сервере такой
транзакции нет. Если ее собирает обработчик, порядок виден в тесте этого обработчика.
Замок из прошлого вызова того же теста при этом считается общим и может снять пару (пропуск).
Строки, которые тест поменял сам и которые записал autoflush первого же запроса сервера, тоже не порядок сервера, а
замок, который тест взял сам (FOR UPDATE, как маршрут перед вызовом функции), считается общим и тоже может
снять пару (пропуск). Если функция сервера сама меняет полученный объект до своего первого запроса, эта запись тоже
достанется тесту (пропуск); запросы через веб-клиент так не ошибаются.
Advisory-блокировка с числом названа числом (adv:719001), со строкой ее началом (adv:strategy), иначе файлом.
Встреча настоящая: выбери один порядок (db_locks.py) и закрепи тестом (`meet` в test_person_locks.py). Разобрал, она
безопасна или риск принят: добавь в lock_order_known.txt причину и строку «первая вторая место», где место это файл и
функция, которые берут первую. Замолчит только это место, остальные пути по паре видны; если это
общая функция, причина должна быть верна для всех, кто ее зовет. «* * место»: все пары с места.
"""
import json
import os
import re
import sys
import weakref
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

KNOWN = Path(__file__).with_name("lock_order_known.txt")
TESTS = str(KNOWN.parent) + os.sep
KEY_SHARE, SHARE, NO_KEY_UPDATE, UPDATE = range(4)
MODES = {"KEY SHARE": KEY_SHARE, "SHARE": SHARE, "NO KEY UPDATE": NO_KEY_UPDATE, "UPDATE": UPDATE}
# какие режимы строки мешают друг другу: документация PostgreSQL, 13.3.2
CONFLICTS = {(KEY_SHARE, UPDATE), (SHARE, NO_KEY_UPDATE), (SHARE, UPDATE),
             (NO_KEY_UPDATE, NO_KEY_UPDATE), (NO_KEY_UPDATE, UPDATE), (UPDATE, UPDATE)}
# внешние ключи в том порядке, в каком база проверяет их при вставке: триггеры идут по имени, а не по колонкам
CHECKS = """SELECT k.conrelid::regclass::text, array_agg(a.attname::text), max(k.confrelid::regclass::text)
FROM pg_constraint k JOIN pg_trigger t ON t.tgconstraint = k.oid AND t.tgrelid = k.conrelid AND t.tgtype & 4 = 4
JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = ANY (k.conkey)
WHERE k.contype = 'f' GROUP BY k.oid, t.tgname ORDER BY t.tgname COLLATE "C" """
LOCKING = re.compile(r'\bFOR (NO KEY UPDATE|UPDATE|KEY SHARE|SHARE)(?: OF ([\w", .]+?))?(?: SKIP LOCKED| NOWAIT)?\s*$')


def conflict(a, b):
    return (min(a, b), max(a, b)) in CONFLICTS


def table(name):
    return name.strip().split(".")[-1].strip('"')


def statement_locks(sql, params, parents, place):
    """[(ресурс, режим)] одной команды. parents: {таблица: [(колонки внешнего ключа, на какую таблицу)]}."""
    sql = " ".join(sql.split())

    def referenced(child, columns, touched=set.issubset):
        # проверка внешнего ключа берет строку родителя FOR KEY SHARE; пустая ссылка ничего не проверяет
        given = params if isinstance(params, dict) else {}
        # несколько строк одной вставкой: параметры названы client_id__0, client_id__1
        tails = {m[1] for name in given if (m := re.fullmatch(r"\w+?(__\d+)", name))} or {""}
        return [(p, KEY_SHARE) for cols, p in parents.get(child, ())
                if p != child and touched(set(cols), columns)
                and any(all(given.get(c + n, given.get(c, "")) is not None for c in cols) for n in tails)]

    if m := re.match(r'UPDATE ([\w".]+) SET (.*?)(?: WHERE|$)', sql):
        changed = set(re.findall(r"(\w+)\s*=", m[2]))
        return [(table(m[1]), NO_KEY_UPDATE), *referenced(table(m[1]), changed, set.intersection)]
    if m := re.match(r'DELETE FROM ([\w".]+)', sql):
        return [(table(m[1]), UPDATE)]
    if m := re.match(r'INSERT INTO ([\w".]+) \((.*?)\)', sql):
        changed = [(table(m[1]), NO_KEY_UPDATE)] if " DO UPDATE SET " in sql else []
        return changed + referenced(table(m[1]), {c.strip().strip('"') for c in m[2].split(",")})
    if m := re.search(r"pg_advisory_xact_lock\((.*)\)", sql):
        values = list(params.values() if isinstance(params, dict) else params or ())
        name = re.search(r"'([^']*)'", m[1]) or re.search(r"'(\w+):", str(values))
        # замок с числом берут из разных файлов: имя по числу. Маленькое второе число: номер замка, большое: хеш строки
        numbers = [str(v) for i, v in enumerate(values) if isinstance(v, int) and (i == 0 or abs(v) < 1000)]
        return [("adv:" + (name[1] if name else ",".join(numbers) or place.split(" ")[0]), UPDATE)]
    if m := LOCKING.search(sql):
        if m[2]:
            names = m[2].split(",")
        else:
            source = re.search(r" FROM (.*?)(?: WHERE| ORDER BY| LIMIT| FOR )", sql)
            names = re.findall(r'(?:^|JOIN |, )([\w".]+)', source[1]) if source else []
        return [(table(n), MODES[m[1]]) for n in names]
    return []


def foreign_keys(rows):
    parents = {}
    for child, columns, parent in rows:
        parents.setdefault(table(child), []).append((tuple(columns), table(parent)))
    return parents


def crossed(transactions, reviewed=frozenset()):
    """{(A, B): (пример A->B, пример B->A)}. transactions: [(замки [(ресурс, режим, место, вызов)], тест)]; A < B.
    Пара это два замка одного вызова: порядок между вызовами задал тест.
    reviewed: разобранные (первая, вторая, место первой); («*», «*», место) это все пары с места."""
    edges = {}
    for locks, test in transactions:
        for j, (b, mode_b, at_b, call_b) in enumerate(locks):
            for i, (a, mode_a, at_a, call_a) in enumerate(locks[:j]):
                if a != b and call_a == call_b and not reviewed & {(a, b, at_a), ("*", "*", at_a)}:
                    before = {}
                    for r, m, *_ in locks[:i + 1]:
                        before[r] = max(m, before.get(r, KEY_SHARE))
                    how = (mode_a, mode_b, frozenset(before.items()))
                    edges.setdefault((a, b), {}).setdefault(how, (at_a, at_b, test))
    found = {}
    for (a, b), there in edges.items():
        for (a1, b1, gate1), one in there.items() if a < b else ():
            for (b2, a2, gate2), two in edges.get((b, a), {}).items():
                # общая блокировка (хотя бы сама A), взятая обеими раньше, не дает им идти одновременно
                gated = any(r == r2 and conflict(m, m2) for r, m in gate1 for r2, m2 in gate2)
                if conflict(a1, a2) and conflict(b1, b2) and not gated:
                    found.setdefault((a, b), (one, two))
    return found


def known_pairs():
    lines = KNOWN.read_text(encoding="utf-8").splitlines()
    return {tuple(line.split(" ", 2)) for line in lines if line and not line.startswith("#")}


def report(found, known):
    lines = []
    for (a, b), (one, two) in sorted(found.items()):
        if (a, b) not in known:
            lines += ["%s и %s" % (a, b), "  %s, затем %s (%s)" % one, "  %s, затем %s (%s)" % two]
    return "\n".join(lines)


class LockOrder:
    def __init__(self, out, worker):
        self.out, self.worker, self.test = out, worker, ""
        self.open, self.seen, self.parents = weakref.WeakKeyDictionary(), {}, None
        self.started = set()  # вызовы теста, в которых сервер уже спрашивал базу
        self.listeners = (("after_cursor_execute", self.executed), ("commit", self.ended), ("rollback", self.ended))
        for name, call in self.listeners:
            event.listen(Engine, name, call)

    def close(self):
        for name, call in self.listeners:
            event.remove(Engine, name, call)

    @staticmethod
    def place():
        frame = sys._getframe(2)
        while frame:
            if frame.f_code.co_filename.startswith(TESTS):
                return None  # запрос самого теста из подмены, которую вызвал сервер
            if "/echo_api/" in frame.f_code.co_filename:
                return "%s %s" % (frame.f_code.co_filename.split("/echo_api/")[1], frame.f_code.co_name)
            frame = frame.f_back
        return None  # подготовка данных самим тестом

    @staticmethod
    def call():
        """Метка вызова сервера из теста; None: запрос обработал сервер. Лежит в первом кадре сервера и живет вместе с
        ним: адрес закончившегося вызова Python отдает следующему, а сам кадр держал бы объекты теста."""
        frame, outer, test = sys._getframe(2), None, None
        while frame:
            if "/echo_api/" in frame.f_code.co_filename:
                outer, test = frame, None
            elif outer and not test and frame.f_code.co_filename.startswith(TESTS):
                test = frame
            frame = frame.f_back
        return outer.f_locals.setdefault("lock_order_call", object()) if test else None

    @staticmethod
    def flushed():
        """Запрос отправил autoflush: сессия перед командой сервера записывает то, что в ней уже поменяли."""
        frame = sys._getframe(2)
        while frame and "/echo_api/" not in frame.f_code.co_filename:
            if frame.f_code.co_name == "_autoflush":
                return True
            frame = frame.f_back
        return False

    def executed(self, conn, cursor, statement, parameters, context, executemany):
        place = self.place()
        # тест сам взял замок перед вызовом функции, как это делает маршрут: замок общий, но порядок не серверный
        own = not place and (LOCKING.search(" ".join(statement.split())) or "pg_advisory_xact_lock" in statement)
        if not (place or own) or cursor.rowcount == 0:
            return
        if self.parents is None:
            self.parents = {}  # запрос ниже сам попадет сюда же
            if conn.dialect.name == "postgresql":
                self.parents = foreign_keys(conn.exec_driver_sql(CHECKS).all())
        locks, calls = self.open.setdefault(conn, ([], []))
        call = ("тест", len(calls)) if own else self.call()
        if call and not own and call not in self.started:
            if self.flushed():
                call = ("тест", call)  # сервер еще ничего не спросил: записывается то, что поменял сам тест
            else:
                self.started.add(call)
        if call not in calls:
            calls.append(call)
        now = calls.index(call)
        for name, mode in statement_locks(statement, parameters, self.parents, place or "тест"):
            if not any(name == n and mode <= m and now == c for n, m, _, c in locks):
                locks.append((name, mode, place or "тест", now))

    def ended(self, conn):
        locks, _ = self.open.pop(conn, ((), ()))
        if len(locks) > 1:
            self.seen.setdefault(tuple(locks), self.test)

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_setup(self, item):
        self.test = item.nodeid
        self.started.clear()

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self):
        part = Path("%s.%d" % (self.out, os.getpid()))
        part.write_text(json.dumps(list(self.seen.items())), encoding="utf-8")
        if not self.worker:  # воркеры pytest-xdist к этому моменту уже закончили
            parts = [p for p in part.parent.glob(Path(self.out).name + ".*") if p.suffix[1:].isdigit()]
            known = known_pairs()
            found = crossed([x for p in parts for x in json.loads(p.read_text(encoding="utf-8"))], known)
            Path(self.out).write_text(report(found, known), encoding="utf-8")


def register(config, out):
    config.pluginmanager.register(LockOrder(out, hasattr(config, "workerinput")), "echo-lock-order")
