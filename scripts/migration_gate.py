#!/usr/bin/env python3
"""Можно ли выкатить миграцию без человека: только добавляющие операции (решение 1250).

Вызывает scripts/deploy_auto_gate.py для каждого НОВОГО файла app/migrations/versions/ между текущим релизом и
выкатываемым коммитом. Файл только читается (разбор ast), не выполняется. Правило закрытое: миграция проходит, если КАЖДАЯ
строка модуля и upgrade() узнана как добавляющая; все неузнанное (цикл, условие, op.execute, вычисляемый текст, чужой
импорт, незнакомый параметр) это ручной выкат, а не ошибка. downgrade() не смотрим: выкат и откат релиза его не вызывают.

Что проходит без человека:
  - новая таблица (op.create_table), индексы, UNIQUE, CHECK и внешние ключи на таблицах, созданных этой же миграцией;
  - новая колонка существующей таблицы (op.add_column): допускает NULL или имеет постоянное значение по умолчанию;
  - на существующей таблице CHECK, индекс, UNIQUE и внешний ключ только по колонкам, добавленным этой же миграцией:
    прежний код их не пишет. CHECK еще и вычисляется на значениях, которые колонки получат от прежнего кода (NULL или
    значение по умолчанию): отвергает их, значит, ручной выкат, иначе вставки прежнего кода остановятся;
  - внешний ключ только с ON DELETE CASCADE или SET NULL (у существующей таблицы только SET NULL): иначе прежний код не
    сможет удалить строку, на которую ссылается новая.
Что всегда ждет человека: удаление, переименование и смена типа (drop_*, alter_column, rename_table), любой SQL текстом
(op.execute, get_bind, bulk_insert: в том числе перенос, правка и удаление данных), ограничения и индексы по прежним
колонкам, ON DELETE CASCADE у существующей таблицы, CHECK и уникальный индекс с условием или выражением по колонке с ON
DELETE SET NULL (удаление строки, на которую она ссылается, обнулит колонку), :слово в тексте SQL (для sa.text это
параметр), правка или удаление уже существующего файла миграции.

Запуск руками: python3 scripts/migration_gate.py ФАЙЛ... (код 0: все добавляющие, 1: есть причины для человека).
Это защита от ошибки, а не от автора с правом записи: содержание миграции проверяют две приемки полного уровня.
"""
import ast
import io
import re
import sys
import tokenize

# Единственное место, где новый файл миграции может быть добавляющим; env.py, шаблон и остальное в app/migrations/ вручную
VERSION_RE = re.compile(r"^app/migrations/versions/[0-9]{4}_[a-z0-9_]{1,80}\.py$")

IMPORTS = {
    "from __future__ import annotations",
    "from typing import Sequence, Union",
    "from typing import Sequence",
    "from typing import Union",
    "import sqlalchemy as sa",
    "from alembic import op",
    "from sqlalchemy.dialects import postgresql",
}
RESERVED = {"op", "sa", "postgresql", "Sequence", "Union", "annotations", "upgrade", "downgrade"}

SA_TYPES = {"BigInteger", "Boolean", "Date", "DateTime", "Double", "Float", "Integer", "JSON", "LargeBinary", "Numeric",
            "SmallInteger", "String", "Text", "Time", "Unicode", "UnicodeText", "Uuid"}
PG_TYPES = {"ARRAY", "BYTEA", "CIDR", "INET", "JSONB", "TIMESTAMP", "UUID"}
TYPE_KW = {"length", "timezone", "precision", "scale", "asdecimal", "as_uuid", "astext_type", "none_as_null"}

COLUMN_KW = {"nullable", "server_default", "comment"}
NEW_TABLE_COLUMN_KW = COLUMN_KW | {"primary_key", "autoincrement", "unique", "index"}
FK_KW = {"name", "ondelete"}

TEXT_TYPES = {"sa.String", "sa.Text", "sa.Unicode", "sa.UnicodeText"}
INT_TYPES = {"sa.SmallInteger", "sa.Integer", "sa.BigInteger"}
BOOL_TEXT = {"true": True, "t": True, "1": True, "false": False, "f": False, "0": False}

# Условие CHECK и WHERE на существующей таблице (Condition): слова SQL, которые не могут быть именем колонки. Вторая
# строка: без кавычек PostgreSQL читает их как функцию, даже если такая колонка есть
SQL_WORDS = {"and", "or", "not", "is", "null", "in", "between", "true", "false", "distinct", "from",
             "user", "current_user", "session_user", "system_user", "current_role", "current_catalog", "current_schema",
             "current_date", "current_time", "current_timestamp", "localtime", "localtimestamp"}
SQL_TOKEN = re.compile(r"\s*(?:(?P<str>'[^']*')|(?P<num>\d+)(?![\w.])|(?P<word>[A-Za-z_][A-Za-z0-9_]*)"
                       r"|(?P<sym><=|>=|<>|!=|[=<>(),~]))")
# sa.text() в значении по умолчанию новой колонки существующей таблицы: только постоянная (без переписывания таблицы)
CONST_DEFAULT = re.compile(r"^(?:'[^'\\]*'(?:::[a-z]+)?|-?\d+(?:\.\d+)?|true|false|now\(\))$", re.I)


UNKNOWN = object()  # значение по умолчанию есть, но здесь не вычисляется


class Manual(Exception):
    """Причина, по которой миграцию выкатывает человек."""

    def __init__(self, node, msg):
        super().__init__(msg)
        self.line = getattr(node, "lineno", 0)


def need(cond, node, msg):
    if not cond:
        raise Manual(node, msg)


def dotted(node):
    """'op.create_table' для Attribute(Name); иначе None."""
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return "%s.%s" % (node.value.id, node.attr)
    return None


def keywords(call, allowed, what):
    out = {}
    for k in call.keywords:
        need(k.arg in allowed, call, "%s: параметр %s" % (what, k.arg or "**"))
        out[k.arg] = k.value
    return out


def sql_closed(text):
    """Текст SQL не выходит за свое место: одна инструкция, без комментариев, кавычки и скобки закрыты."""
    outside = re.sub(r"'[^']*'", "''", text)
    if "\0" in text or outside.replace("''", "").count("'") or re.search(r"[A-Za-z0-9_&]'", outside):
        return False  # буква перед кавычкой: E'...', U&'...' (в них \\' не закрывает строку)
    if re.search(r"(?<![:\w]):\w", text):
        return False  # sa.text читает :слово как параметр даже внутри кавычек (в базе будет NULL), а из \: убирает слеш
    if any(x in outside for x in (";", "--", "/*", "$", "\\", '"')):
        return False
    depth = 0
    for ch in outside:
        depth += (ch == "(") - (ch == ")")
        if depth < 0:
            return False
    return depth == 0


class Condition:
    """Условие SQL на значениях новых колонок, какими их оставит прежний код: NULL или значение по умолчанию.

    Понимает только малую часть SQL с однозначным для PostgreSQL порядком (одно сравнение на уровень скобок) и строгими
    типами; все прочее это Manual. Логика трехзначная: None это NULL.
    """

    def __init__(self, node, text, columns):
        self.node, self.columns, self.used = node, columns, False
        self.tokens, pos, text = [], 0, text.strip()
        while pos < len(text):
            m = SQL_TOKEN.match(text, pos)
            self.need(m, "не разобрано")
            self.tokens.append((m.lastgroup, m.group(m.lastgroup)))
            pos = m.end()
        self.i = 0

    def need(self, cond, msg):
        need(cond, self.node, "условие по новым колонкам: %s" % msg)

    def value(self):
        v = self.either()
        self.need(self.i == len(self.tokens), "не разобрано")
        self.need(v is None or isinstance(v, bool), "не логическое")
        self.need(self.used, "нет новых колонок")
        return v

    # --- чтение ---
    def take(self, *words):
        """Следующий знак или слово из words (строчными), если он там стоит; иначе None и позиция прежняя."""
        if self.i < len(self.tokens):
            kind, val = self.tokens[self.i]
            if kind in ("word", "sym") and val.lower() in words:
                self.i += 1
                return val.lower()
        return None

    def expect(self, word):
        self.need(self.take(word), "не разобрано")

    def logical(self, v):
        self.need(v is None or isinstance(v, bool), "не логическое")
        return v

    def either(self):
        v = self.both()  # одиночное значение: тип проверит тот, кто его использует
        while self.take("or"):
            a, b = self.logical(v), self.logical(self.both())
            v = True if a is True or b is True else (None if a is None or b is None else False)
        return v

    def both(self):
        v = self.negation()
        while self.take("and"):
            a, b = self.logical(v), self.logical(self.negation())
            v = False if a is False or b is False else (None if a is None or b is None else True)
        return v

    def negation(self):
        if self.take("not"):
            return self.invert(self.logical(self.negation()))
        return self.predicate()

    @staticmethod
    def invert(v):
        return None if v is None else not v

    def predicate(self):
        a = self.primary()
        if self.take("is"):
            no = bool(self.take("not"))
            if self.take("distinct"):
                self.expect("from")
                b = self.primary()
                r = (a is not b) if a is None or b is None else not self.equal(a, b)
            else:
                word = self.take("null", "true", "false")
                self.need(word, "не разобрано")
                r = a is None if word == "null" else self.logical(a) is (word == "true")
            return not r if no else r
        no = bool(self.take("not"))
        if self.take("in"):
            self.expect("(")
            found = [self.equal(a, self.primary())]
            while self.take(","):
                found.append(self.equal(a, self.primary()))
            self.expect(")")
            r = True if True in found else (None if None in found else False)
            return self.invert(r) if no else r
        if self.take("between"):
            low = self.primary()
            self.expect("and")
            x, y = self.less(low, a, True), self.less(a, self.primary(), True)
            r = False if x is False or y is False else (None if x is None or y is None else True)
            return self.invert(r) if no else r
        self.need(not no, "не разобрано")
        op = self.take("=", "<>", "!=", "<", ">", "<=", ">=", "~")
        if op is None:
            return a
        b = self.primary()
        if op == "~":
            self.need(a is None, "регулярное выражение на значении по умолчанию")
            return None
        if op in ("=", "<>", "!="):
            r = self.equal(a, b)
            return r if op == "=" else self.invert(r)
        return self.less(a, b, op == "<=") if op in ("<", "<=") else self.less(b, a, op == ">=")

    def equal(self, a, b):
        if a is None or b is None:
            return None
        self.need(type(a) is type(b), "сравнение разных типов")
        return a == b

    def less(self, a, b, or_equal):
        if a is None or b is None:
            return None
        self.need(type(a) is int and type(b) is int, "порядок не чисел")  # порядок строк зависит от базы
        return a <= b if or_equal else a < b

    def primary(self):
        if self.take("("):
            v = self.either()
            self.expect(")")
            return v
        self.need(self.i < len(self.tokens), "не разобрано")
        kind, val = self.tokens[self.i]
        self.i += 1
        if kind == "num":
            return int(val)
        if kind == "str":
            return val[1:-1]
        self.need(kind == "word", "не разобрано")
        word = val.lower()  # без кавычек PostgreSQL читает имя строчными
        if word in ("null", "true", "false"):
            return {"null": None, "true": True, "false": False}[word]
        if self.take("("):
            return self.function(word)
        self.need(word not in SQL_WORDS and word in self.columns, "прежняя колонка или неизвестное имя %s" % val)
        self.used = True
        v = self.columns[word]
        self.need(v is not UNKNOWN, "значение по умолчанию %s не вычисляется" % val)
        return v

    def function(self, name):
        args = [self.either()]
        while self.take(","):
            args.append(self.either())
        self.expect(")")
        self.need(name in ("length", "char_length", "lower", "upper", "btrim"), "функция %s" % name)
        self.need(len(args) == 1 or (name == "btrim" and len(args) == 2), "функция %s" % name)
        self.need(all(a is None or isinstance(a, str) for a in args), "функция %s не от строки" % name)
        if None in args:
            return None
        if name in ("length", "char_length"):
            return len(args[0])
        if name == "btrim":
            return args[0].strip(args[1] if len(args) == 2 else " ")
        self.need(args[0].isascii(), "регистр зависит от базы")
        return args[0].lower() if name == "lower" else args[0].upper()


class Checker:
    def __init__(self, tree):
        self.tree = tree
        self.consts = {}
        self.type_helpers = {}
        self.new_tables = set()   # (схема, таблица), созданные этой миграцией
        self.added = {}           # (схема, таблица) -> {колонка: что в ней оставит прежний код} (None: NULL)
        self.not_null = {}        # новая таблица -> колонки NOT NULL
        self.set_null = {}        # таблица -> колонки внешних ключей ON DELETE SET NULL
        self.checks = []          # (вызов, таблица, текст SQL): CHECK и уникальные индексы с условием или выражением

    # --- модуль ---
    def run(self):
        upgrades = []
        for i, st in enumerate(self.tree.body):
            if isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant) and isinstance(st.value.value, str):
                continue
            if isinstance(st, (ast.Import, ast.ImportFrom)):
                need(ast.unparse(st) in IMPORTS, st, "импорт «%s»" % ast.unparse(st)[:80])
            elif isinstance(st, (ast.Assign, ast.AnnAssign)):
                self.module_const(st)
            elif isinstance(st, ast.FunctionDef):
                self.plain_function(st)
                if st.name == "upgrade":
                    upgrades.append(st)
                elif st.name != "downgrade":
                    self.type_helper(st)
            else:
                raise Manual(st, "код на уровне модуля (%s)" % type(st).__name__)
        need(len(upgrades) == 1, self.tree, "нет ровно одной функции upgrade()")
        for name in ("revision", "down_revision"):
            need(isinstance(self.consts.get(name), str), self.tree, "%s не строка" % name)
        for name in ("branch_labels", "depends_on"):
            need(self.consts.get(name) is None, self.tree, "%s задан" % name)
        for st in upgrades[0].body:
            self.operation(st)
        for node, key, text in self.checks:
            words = set(re.findall(r"\w+", re.sub(r"'[^']*'", " ", text).lower()))
            # имя таблицы в условии это вся строка (z IS NOT NULL, num_nulls(z.*)), то есть все ее колонки
            both = sorted(c for c in self.set_null.get(key, ()) if {c, key[1]} & words)
            need(not both, node, "CHECK или UNIQUE с условием по колонке с ON DELETE SET NULL (%s): удаление строки, на "
                 "которую она ссылается, может его нарушить" % ", ".join(both))

    def module_const(self, st):
        if isinstance(st, ast.AnnAssign):
            target = st.target
            names = [n for n in ast.walk(st.annotation) if not isinstance(
                n, (ast.Name, ast.Subscript, ast.Tuple, ast.Constant, ast.Load))]
            need(not names, st, "вычисляемая аннотация")
        else:
            need(len(st.targets) == 1, st, "множественное присваивание")
            target = st.targets[0]
        need(isinstance(target, ast.Name) and target.id not in RESERVED and target.id not in self.consts
             and target.id not in self.type_helpers, st, "присваивание на уровне модуля")
        need(st.value is not None, st, "присваивание без значения")
        try:
            self.consts[target.id] = ast.literal_eval(st.value)
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            raise Manual(st, "вычисляемая константа %s" % target.id)

    @staticmethod
    def plain_function(fn):
        a = fn.args
        need(not fn.decorator_list and not (a.args or a.posonlyargs or a.kwonlyargs or a.vararg or a.kwarg)
             and (fn.returns is None or isinstance(fn.returns, ast.Constant)), fn,
             "функция %s с параметрами или декоратором" % fn.name)

    def type_helper(self, fn):
        """def _json(): return <тип>: распространенный способ не повторять тип JSONB."""
        need(fn.name not in RESERVED and fn.name not in self.consts and fn.name not in self.type_helpers, fn,
             "повторное имя %s" % fn.name)
        body = [s for s in fn.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
        need(len(body) == 1 and isinstance(body[0], ast.Return) and body[0].value is not None, fn,
             "вспомогательная функция %s" % fn.name)
        self.column_type(body[0].value)
        self.type_helpers[fn.name] = True

    # --- значения ---
    def const(self, node, what):
        if isinstance(node, ast.Name) and node.id in self.consts:
            return self.consts[node.id]
        try:
            return ast.literal_eval(node)
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            raise Manual(node, "%s: значение не записано прямо" % what)

    def string(self, node, what):
        v = self.const(node, what)
        need(isinstance(v, str) and v, node, "%s: нужна строка" % what)
        return v

    def names(self, node, what):
        v = self.const(node, what)
        need(isinstance(v, (list, tuple)) and v and all(isinstance(x, str) and x for x in v), node,
             "%s: нужен список колонок" % what)
        return list(v)

    def sql(self, node, what):
        """Текст SQL: строка или sa.text(строка)."""
        if isinstance(node, ast.Call) and dotted(node.func) == "sa.text":
            need(len(node.args) == 1 and not node.keywords, node, "%s: sa.text с параметрами" % what)
            node = node.args[0]
        text = self.string(node, what)
        need(sql_closed(text), node, "%s: SQL не разобран" % what)
        return text

    def column_type(self, node):
        name = dotted(node)
        if name:  # sa.Text без скобок
            need(self.known_type(name), node, "тип %s" % name)
            return
        need(isinstance(node, ast.Call), node, "тип колонки не разобран")
        if isinstance(node.func, ast.Name):
            need(node.func.id in self.type_helpers and not node.args and not node.keywords, node, "тип колонки не разобран")
            return
        if isinstance(node.func, ast.Attribute) and node.func.attr == "with_variant":
            self.column_type(node.func.value)
            need(len(node.args) == 2 and not node.keywords and self.const(node.args[1], "тип") == "postgresql", node,
                 "with_variant")
            self.column_type(node.args[0])
            return
        name = dotted(node.func)
        need(name is not None and self.known_type(name), node, "тип %s" % (name or "не разобран"))
        for v in list(node.args) + list(keywords(node, TYPE_KW, "тип %s" % name).values()):
            if isinstance(v, (ast.Call, ast.Attribute)):
                self.column_type(v)  # ARRAY(sa.Text()), JSONB(astext_type=sa.Text())
            else:
                need(isinstance(self.const(v, "тип %s" % name), (int, type(None))), v, "тип %s" % name)

    @staticmethod
    def known_type(name):
        mod, _, t = name.partition(".")
        return (mod == "sa" and t in SA_TYPES) or (mod == "postgresql" and t in PG_TYPES)

    def constant_default(self, node):
        """Значение по умолчанию, которое PostgreSQL не вычисляет построчно и которое не выходит за свое место."""
        if isinstance(node, ast.Call):
            name = dotted(node.func)
            if name in ("sa.false", "sa.true") and not node.args and not node.keywords:
                return
            if ast.unparse(node) == "sa.func.now()":
                return
            if name == "sa.text":
                need(CONST_DEFAULT.match(self.sql(node, "server_default").strip()), node, "server_default не постоянный")
                return
            raise Manual(node, "server_default не постоянный")
        need(isinstance(self.const(node, "server_default"), str), node, "server_default не постоянный")

    def flag(self, kw, name, default):
        if name not in kw:
            return default
        v = self.const(kw[name], name)
        need(isinstance(v, bool), kw[name], "%s: нужно True или False" % name)
        return v

    # --- части таблиц ---
    def foreign_key(self, call, new_table):
        """sa.ForeignKey('таблица.колонка', ondelete=...) внутри колонки."""
        kw = keywords(call, FK_KW, "ForeignKey")
        need(len(call.args) == 1, call, "ForeignKey")
        self.string(call.args[0], "ForeignKey")
        return self.fk_kw(call, kw, new_table)

    def fk_kw(self, call, kw, new_table):
        if "name" in kw:
            self.string(kw["name"], "имя внешнего ключа")
        od = self.const(kw["ondelete"], "ondelete") if "ondelete" in kw else None
        need(od in ("CASCADE", "SET NULL"), call, "внешний ключ без ON DELETE CASCADE или SET NULL (прежний код не сможет "
             "удалить строку, на которую ссылается новая)")
        need(new_table or od != "CASCADE", call, "ON DELETE CASCADE у существующей таблицы (удалит прежние строки)")
        return od

    def column(self, node, new_table):
        need(isinstance(node, ast.Call) and dotted(node.func) == "sa.Column", node, "колонка не разобрана")
        what = "sa.Column"
        kw = keywords(node, NEW_TABLE_COLUMN_KW if new_table else COLUMN_KW, what)
        need(len(node.args) >= 2, node, "колонка без имени или типа")
        name = self.string(node.args[0], "имя колонки")
        self.column_type(node.args[1])
        for k in ("primary_key", "unique", "index"):
            self.flag(kw, k, False)
        nullable = self.flag(kw, "nullable", not self.flag(kw, "primary_key", False))
        fks = node.args[2:]
        for fk in fks:
            need(isinstance(fk, ast.Call) and dotted(fk.func) == "sa.ForeignKey", fk, "колонка %s: не ForeignKey" % name)
            need(self.foreign_key(fk, new_table) != "SET NULL" or nullable, fk,
                 "колонка %s: ON DELETE SET NULL при NOT NULL" % name)
        if "autoincrement" in kw:
            need(self.const(kw["autoincrement"], "autoincrement") in (True, False, "auto"), node, "autoincrement")
        if "comment" in kw:
            self.string(kw["comment"], "comment")
        default = "server_default" in kw and not (
            isinstance(kw["server_default"], ast.Constant) and kw["server_default"].value is None)
        if new_table:
            if default and not (isinstance(kw["server_default"], ast.Constant)
                                and isinstance(kw["server_default"].value, str)):
                self.new_table_default(kw["server_default"])
        else:
            if default:
                self.constant_default(kw["server_default"])
            need(nullable or default, node, "колонка %s: NOT NULL без значения по умолчанию" % name)
            need(not (fks and default), node, "колонка %s: внешний ключ со значением по умолчанию" % name)
            if default:
                kind = node.args[1].func if isinstance(node.args[1], ast.Call) else node.args[1]
                return name, nullable, self.default_value(dotted(kind), kw["server_default"])
        return name, nullable, None

    def default_value(self, type_name, node):
        """Значение по умолчанию как значение Python; UNKNOWN, если тип или запись не из простых."""
        if isinstance(node, ast.Call):
            name = dotted(node.func)
            if name in ("sa.false", "sa.true"):
                return name == "sa.true" if type_name == "sa.Boolean" else UNKNOWN
            if name != "sa.text":
                return UNKNOWN
            text = self.sql(node, "server_default").strip()
            quoted = re.fullmatch(r"'([^']*)'", text)
            if not quoted and type_name in TEXT_TYPES:
                return UNKNOWN
            text = quoted.group(1) if quoted else text
        else:
            text = self.const(node, "server_default")
        if type_name in TEXT_TYPES:
            return text
        if type_name in INT_TYPES and re.fullmatch(r"-?[0-9]{1,18}", text):
            return int(text)
        if type_name == "sa.Boolean":
            return BOOL_TEXT.get(text.lower(), UNKNOWN)
        return UNKNOWN

    def new_table_default(self, node):
        if isinstance(node, ast.Call) and dotted(node.func) == "sa.text":
            self.sql(node, "server_default")
        else:
            self.constant_default(node)

    def table_element(self, node, key, not_null, set_null):
        """not_null и set_null: колонки NOT NULL и колонки внешних ключей ON DELETE SET NULL таблицы key."""
        need(isinstance(node, ast.Call), node, "create_table: элемент не разобран")
        name = dotted(node.func)
        if name == "sa.Column":
            column, nullable, _ = self.column(node, True)
            if not nullable:
                not_null.add(column)
            if any(self.foreign_key(fk, True) == "SET NULL" for fk in node.args[2:]):
                set_null.add(column)
        elif name == "sa.CheckConstraint":
            kw = keywords(node, {"name"}, name)
            need(len(node.args) == 1, node, name)
            self.checks.append((node, key, self.sql(node.args[0], name)))
            self.opt_name(kw)
        elif name in ("sa.PrimaryKeyConstraint", "sa.UniqueConstraint"):
            kw = keywords(node, {"name"}, name)
            need(node.args, node, name)
            cols = [self.string(a, name) for a in node.args]
            if name == "sa.PrimaryKeyConstraint":
                not_null.update(cols)
            self.opt_name(kw)
        elif name == "sa.ForeignKeyConstraint":
            kw = keywords(node, FK_KW, name)
            need(len(node.args) == 2, node, name)
            cols = self.names(node.args[0], name)
            self.names(node.args[1], name)
            if self.fk_kw(node, kw, True) == "SET NULL":
                set_null.update(cols)
        else:
            raise Manual(node, "create_table: элемент %s" % (name or "не разобран"))

    def opt_name(self, kw):
        if "name" in kw:
            self.string(kw["name"], "имя ограничения")

    def schema(self, kw, key="schema"):
        v = self.const(kw[key], key) if key in kw else None
        need(v is None or (isinstance(v, str) and v), self.tree, key)
        return v or "public"

    # --- операции ---
    def operation(self, st):
        if isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant):
            return  # описание функции
        if isinstance(st, ast.Pass):
            return
        need(isinstance(st, ast.Expr) and isinstance(st.value, ast.Call), st,
             "upgrade(): %s вместо прямого вызова операции" % type(st).__name__)
        call = st.value
        name = dotted(call.func) or ""
        need(name.startswith("op."), call, "upgrade(): вызов не операции alembic")
        handler = getattr(self, "op_" + name[3:], None)
        need(handler is not None, call, "%s не добавляющая операция" % name)
        need(not any(isinstance(a, ast.Starred) for a in call.args), call, "%s: параметры через *" % name)
        handler(call)

    def op_create_table(self, call):
        kw = keywords(call, {"schema"}, "op.create_table")
        need(call.args, call, "op.create_table без имени")
        table = self.string(call.args[0], "op.create_table")
        key = (self.schema(kw), table)
        not_null, set_null = set(), set()
        for el in call.args[1:]:
            self.table_element(el, key, not_null, set_null)
        need(not not_null & set_null, call, "ON DELETE SET NULL при NOT NULL: %s" % ", ".join(sorted(not_null & set_null)))
        self.new_tables.add(key)
        self.not_null[key] = not_null
        self.set_null[key] = set_null

    def op_add_column(self, call):
        kw = keywords(call, {"schema"}, "op.add_column")
        need(len(call.args) == 2, call, "op.add_column: параметры")
        key = (self.schema(kw), self.string(call.args[0], "op.add_column"))
        name, nullable, default = self.column(call.args[1], key in self.new_tables)
        self.added.setdefault(key, {})[name] = default
        if any(self.foreign_key(fk, key in self.new_tables) == "SET NULL" for fk in call.args[1].args[2:]):
            self.set_null.setdefault(key, set()).add(name)
        if key in self.new_tables and not nullable:
            self.not_null[key].add(name)

    def new_columns_only(self, call, key, cols, what, no_default=False):
        """Ограничение или индекс существующей таблицы держится только на колонках этой же миграции."""
        added = self.added.get(key, {})
        old = [c for c in cols if c not in added]
        need(not old, call, "%s на существующей таблице %s по прежней колонке %s" % (what, key[1], ", ".join(old[:5])))
        if no_default:
            need(all(added[c] is None for c in cols), call,
                 "%s на существующей таблице %s: у колонки есть значение по умолчанию" % (what, key[1]))

    def op_create_index(self, call):
        what = "op.create_index"
        kw = keywords(call, {"unique", "schema", "postgresql_where"}, what)
        need(len(call.args) == 3, call, "%s: параметры" % what)
        self.string(call.args[0], what)
        key = (self.schema(kw), self.string(call.args[1], what))
        unique = self.flag(kw, "unique", False)
        where = self.sql(kw["postgresql_where"], what) if "postgresql_where" in kw else None
        if unique and where is not None:
            self.checks.append((call, key, where))
        if key in self.new_tables:
            if isinstance(call.args[2], (ast.List, ast.Tuple)):
                need(call.args[2].elts, call, "%s: нет колонок" % what)
                for el in call.args[2].elts:
                    if not isinstance(el, ast.Call):
                        self.string(el, what)
                        continue
                    text = self.sql(el, what)
                    if unique:
                        self.checks.append((call, key, text))
            else:
                self.names(call.args[2], what)
            return
        self.new_columns_only(call, key, self.names(call.args[2], what), what, no_default=unique)
        if where is not None:
            Condition(call, where, self.added[key]).value()

    def op_create_unique_constraint(self, call):
        what = "op.create_unique_constraint"
        kw = keywords(call, {"schema"}, what)
        need(len(call.args) == 3, call, "%s: параметры" % what)
        self.string(call.args[0], what)
        key = (self.schema(kw), self.string(call.args[1], what))
        cols = self.names(call.args[2], what)
        if key not in self.new_tables:
            self.new_columns_only(call, key, cols, what, no_default=True)

    def op_create_check_constraint(self, call):
        what = "op.create_check_constraint"
        kw = keywords(call, {"schema"}, what)
        need(len(call.args) == 3, call, "%s: параметры" % what)
        self.string(call.args[0], what)
        key = (self.schema(kw), self.string(call.args[1], what))
        text = self.sql(call.args[2], what)
        self.checks.append((call, key, text))
        if key not in self.new_tables:
            need(Condition(call, text, self.added.get(key, {})).value() is not False, call,
                 "%s: %s отвергнет строки прежнего кода (новые колонки в них NULL или по умолчанию)" % (what, key[1]))

    def op_create_foreign_key(self, call):
        what = "op.create_foreign_key"
        kw = keywords(call, {"ondelete", "source_schema", "referent_schema"}, what)
        need(len(call.args) == 5, call, "%s: параметры" % what)
        self.string(call.args[0], what)
        key = (self.schema(kw, "source_schema"), self.string(call.args[1], what))
        self.schema(kw, "referent_schema")
        self.string(call.args[2], what)
        cols = self.names(call.args[3], what)
        self.names(call.args[4], what)
        new = key in self.new_tables
        od = self.fk_kw(call, {k: v for k, v in kw.items() if k == "ondelete"}, new)
        if new:
            need(od != "SET NULL" or not self.not_null[key] & set(cols), call, "%s: ON DELETE SET NULL при NOT NULL" % what)
        else:
            self.new_columns_only(call, key, cols, what, no_default=True)
        if od == "SET NULL":
            self.set_null.setdefault(key, set()).update(cols)


def reasons(source):
    """Причины, по которым миграцию выкатывает человек; пустой список: только добавляющие операции.

    source: байты файла, как их прочитает Python на сервере (строка кодируется в UTF-8)."""
    try:
        data = source.encode("utf-8") if isinstance(source, str) else source
        # другая кодировка в шапке файла показала бы Python не тот текст, который видят приемки
        need(tokenize.detect_encoding(io.BytesIO(data).readline)[0] == "utf-8", None, "кодировка файла не UTF-8")
        tree = ast.parse(data)
        Checker(tree).run()
    except Manual as e:
        return ["строка %d: %s" % (e.line, clean(str(e)))]
    except (SyntaxError, ValueError, RecursionError, MemoryError) as e:
        return ["файл не разобран: %s" % clean(str(e))]
    return []


def clean(text):
    """Текст идет в аннотацию GitHub: одна строка без управляющих символов."""
    return re.sub(r"[\x00-\x1f\x7f]+", " ", text)[:300]


def main(argv):
    bad = 0
    for path in argv:
        with open(path, "rb") as f:
            why = reasons(f.read())
        print("%s: %s" % (path, "; ".join(why) if why else "только добавляющие операции"))
        bad = bad or bool(why)
    return int(bad)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("нужен хотя бы один файл миграции")
    sys.exit(main(sys.argv[1:]))
