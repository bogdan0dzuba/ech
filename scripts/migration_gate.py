#!/usr/bin/env python3
"""Можно ли выкатить миграцию без человека: только добавляющие операции (дополнение к решению 739).

Вызывает scripts/deploy_auto_gate.py для каждого НОВОГО файла app/migrations/versions/ между текущим релизом и
выкатываемым коммитом. Файл только читается (разбор ast), не выполняется. Правило закрытое: миграция проходит, если КАЖДАЯ
строка модуля и upgrade() узнана как добавляющая; все неузнанное (цикл, условие, op.execute, вычисляемый текст, чужой
импорт, незнакомый параметр) это ручной выкат, а не ошибка. downgrade() не смотрим: выкат и откат релиза его не вызывают.

Что проходит без человека:
  - новая таблица (op.create_table), индексы, UNIQUE, CHECK и внешние ключи на таблицах, созданных этой же миграцией;
  - новая колонка существующей таблицы (op.add_column): допускает NULL или имеет постоянное значение по умолчанию;
  - на существующей таблице CHECK, индекс, UNIQUE и внешний ключ только по колонкам, добавленным этой же миграцией:
    прежний код их не пишет, поэтому его вставки и правки ограничение не заденет.
Что всегда ждет человека: удаление, переименование и смена типа (drop_*, alter_column, rename_table), любой SQL текстом
(op.execute, get_bind, bulk_insert: в том числе перенос, правка и удаление данных), ограничения и индексы по прежним
колонкам, ON DELETE CASCADE у существующей таблицы, правка или удаление уже существующего файла миграции.

Запуск руками: python3 scripts/migration_gate.py ФАЙЛ... (код 0: все добавляющие, 1: есть причины для человека).
Это защита от ошибки, а не от автора с правом записи: содержание миграции проверяют две приемки полного уровня.
"""
import ast
import re
import sys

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
ONDELETE = {None, "CASCADE", "SET NULL", "RESTRICT", "NO ACTION"}

# Условие CHECK и WHERE на существующей таблице: кроме новых колонок допустимы только эти слова
SQL_WORDS = {"and", "or", "not", "is", "null", "in", "between", "true", "false", "distinct", "from"}
SQL_FUNCS = {"length", "char_length", "lower", "upper", "btrim"}
SQL_TOKEN = re.compile(r"\s+|(?P<str>'[^']*')|(?P<num>\d+(?:\.\d+)?)|(?P<word>[A-Za-z_][A-Za-z0-9_]*)"
                       r"|(?P<sym><=|>=|<>|!=|[=<>(),~])")
# sa.text() в значении по умолчанию новой колонки существующей таблицы: только постоянная (без переписывания таблицы)
CONST_DEFAULT = re.compile(r"^(?:'[^'\\]*'(?:::[a-z]+)?|-?\d+(?:\.\d+)?|true|false|now\(\))$", re.I)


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
    if any(x in outside for x in (";", "--", "/*", "$", "\\", '"')):
        return False
    depth = 0
    for ch in outside:
        depth += (ch == "(") - (ch == ")")
        if depth < 0:
            return False
    return depth == 0


def only_new_columns(text, columns):
    """Условие (уже проверенное sql_closed) использует только колонки columns, простые сравнения и SQL_FUNCS."""
    pos, seen = 0, False
    while pos < len(text):
        m = SQL_TOKEN.match(text, pos)
        if not m:
            return False
        word = m.group("word")
        if word:
            if word in columns:
                seen = True
            elif word.lower() in SQL_FUNCS:
                if not text[m.end():].lstrip().startswith("("):
                    return False
            elif word.lower() not in SQL_WORDS:
                return False
        pos = m.end()
    return seen


class Checker:
    def __init__(self, tree):
        self.tree = tree
        self.consts = {}
        self.type_helpers = {}
        self.new_tables = set()   # (схема, таблица), созданные этой миграцией
        self.added = {}           # (схема, таблица) -> {колонка: есть ли значение по умолчанию}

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
        self.fk_kw(call, kw, new_table)

    def fk_kw(self, call, kw, new_table):
        if "name" in kw:
            self.string(kw["name"], "имя внешнего ключа")
        od = self.const(kw["ondelete"], "ondelete") if "ondelete" in kw else None
        need(od in ONDELETE, call, "ondelete %r" % (od,))
        need(new_table or od != "CASCADE", call, "ON DELETE CASCADE у существующей таблицы (удалит прежние строки)")
        return od

    def column(self, node, new_table):
        need(isinstance(node, ast.Call) and dotted(node.func) == "sa.Column", node, "колонка не разобрана")
        what = "sa.Column"
        kw = keywords(node, NEW_TABLE_COLUMN_KW if new_table else COLUMN_KW, what)
        need(len(node.args) >= 2, node, "колонка без имени или типа")
        name = self.string(node.args[0], "имя колонки")
        self.column_type(node.args[1])
        fks = node.args[2:]
        for fk in fks:
            need(isinstance(fk, ast.Call) and dotted(fk.func) == "sa.ForeignKey", fk, "колонка %s: не ForeignKey" % name)
            self.foreign_key(fk, new_table)
        for k in ("primary_key", "unique", "index"):
            self.flag(kw, k, False)
        if "autoincrement" in kw:
            need(self.const(kw["autoincrement"], "autoincrement") in (True, False, "auto"), node, "autoincrement")
        if "comment" in kw:
            self.string(kw["comment"], "comment")
        nullable = self.flag(kw, "nullable", True)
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
        return name, default

    def new_table_default(self, node):
        if isinstance(node, ast.Call) and dotted(node.func) == "sa.text":
            self.sql(node, "server_default")
        else:
            self.constant_default(node)

    def table_element(self, node):
        need(isinstance(node, ast.Call), node, "create_table: элемент не разобран")
        name = dotted(node.func)
        if name == "sa.Column":
            self.column(node, True)
        elif name == "sa.CheckConstraint":
            kw = keywords(node, {"name"}, name)
            need(len(node.args) == 1, node, name)
            self.sql(node.args[0], name)
            self.opt_name(kw)
        elif name in ("sa.PrimaryKeyConstraint", "sa.UniqueConstraint"):
            kw = keywords(node, {"name"}, name)
            need(node.args, node, name)
            for a in node.args:
                self.string(a, name)
            self.opt_name(kw)
        elif name == "sa.ForeignKeyConstraint":
            kw = keywords(node, FK_KW, name)
            need(len(node.args) == 2, node, name)
            self.names(node.args[0], name)
            self.names(node.args[1], name)
            self.fk_kw(node, kw, True)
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
        for el in call.args[1:]:
            self.table_element(el)
        self.new_tables.add((self.schema(kw), table))

    def op_add_column(self, call):
        kw = keywords(call, {"schema"}, "op.add_column")
        need(len(call.args) == 2, call, "op.add_column: параметры")
        key = (self.schema(kw), self.string(call.args[0], "op.add_column"))
        name, default = self.column(call.args[1], key in self.new_tables)
        self.added.setdefault(key, {})[name] = default

    def new_columns_only(self, call, key, cols, what, no_default=False):
        """Ограничение или индекс существующей таблицы держится только на колонках этой же миграции."""
        added = self.added.get(key, {})
        old = [c for c in cols if c not in added]
        need(not old, call, "%s на существующей таблице %s по прежней колонке %s" % (what, key[1], ", ".join(old[:5])))
        if no_default:
            need(not any(added[c] for c in cols), call,
                 "%s на существующей таблице %s: у колонки есть значение по умолчанию" % (what, key[1]))

    def op_create_index(self, call):
        what = "op.create_index"
        kw = keywords(call, {"unique", "schema", "postgresql_where"}, what)
        need(len(call.args) == 3, call, "%s: параметры" % what)
        self.string(call.args[0], what)
        key = (self.schema(kw), self.string(call.args[1], what))
        unique = self.flag(kw, "unique", False)
        where = self.sql(kw["postgresql_where"], what) if "postgresql_where" in kw else None
        if key in self.new_tables:
            if isinstance(call.args[2], (ast.List, ast.Tuple)):
                need(call.args[2].elts, call, "%s: нет колонок" % what)
                for el in call.args[2].elts:
                    self.sql(el, what) if isinstance(el, ast.Call) else self.string(el, what)
            else:
                self.names(call.args[2], what)
            return
        self.new_columns_only(call, key, self.names(call.args[2], what), what, no_default=unique)
        if where is not None:
            need(only_new_columns(where, self.added[key]), call, "%s: условие не только по новым колонкам" % what)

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
        need(key in self.new_tables or only_new_columns(text, self.added.get(key, {})), call,
             "%s на существующей таблице %s не только по новым колонкам" % (what, key[1]))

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
        self.fk_kw(call, {k: v for k, v in kw.items() if k == "ondelete"}, new)
        if not new:
            self.new_columns_only(call, key, cols, what, no_default=True)


def reasons(source):
    """Причины, по которым миграцию выкатывает человек; пустой список: только добавляющие операции."""
    try:
        tree = ast.parse(source)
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
        with open(path, encoding="utf-8") as f:
            why = reasons(f.read())
        print("%s: %s" % (path, "; ".join(why) if why else "только добавляющие операции"))
        bad = bad or bool(why)
    return int(bad)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("нужен хотя бы один файл миграции")
    sys.exit(main(sys.argv[1:]))
