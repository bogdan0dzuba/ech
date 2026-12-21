"""Какие миграции выкатываются без человека (scripts/migration_gate.py, решение 1250).

1. Настоящие миграции репозитория: добавляющие проходят, с удалением, правкой данных и SQL текстом нет.
2. Каждая запрещенная операция и каждый обход (псевдоним, цикл, ** и т.п.) по отдельности: добавленная к проходящей
   миграции строка делает ее ручной.
"""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import migration_gate as m  # noqa: E402

VERSIONS = ROOT / "app" / "migrations" / "versions"

HEAD = '''"""Описание."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0200'
down_revision: Union[str, Sequence[str], None] = '0199'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None
'''


def mig(*lines, top=""):
    return HEAD + top + "\n\ndef upgrade() -> None:\n" + "".join("    %s\n" % x for x in lines) + (
        "\n\ndef downgrade() -> None:\n    op.drop_table('t_new')\n")


COL = "op.add_column('client', sa.Column('x', sa.String(8), nullable=True))"
COL_DEF = "op.add_column('client', sa.Column('y', sa.Integer(), server_default='0', nullable=False))"
NEW = "op.create_table('t_new', sa.Column('id', sa.Uuid(), primary_key=True), sa.Column('n', sa.Integer()))"


class RealMigrations(unittest.TestCase):
    def reasons(self, num):
        path = list(VERSIONS.glob(num + "_*.py"))
        self.assertEqual(len(path), 1, num)
        return m.reasons(path[0].read_text(encoding="utf-8"))

    def test_additive(self):
        for num in ("0090", "0093", "0095", "0097", "0098", "0099", "0100", "0102", "0103"):
            self.assertEqual(self.reasons(num), [], num)

    def test_manual(self):
        for num, part in (("0042", "drop_constraint"),   # замена CHECK
                          ("0049", "op.execute"),        # перенос данных
                          ("0069", "op.execute"),        # UPDATE прежних строк
                          ("0076", "NEW_REASONS"),       # вычисляемый текст и замена CHECK
                          ("0092", "started_on"),        # CHECK с прежней колонкой started_on
                          ("0101", "op.execute")):       # функции и триггеры текстом
            why = self.reasons(num)
            self.assertEqual(len(why), 1, num)
            self.assertIn(part, why[0], num)

    def test_no_real_migration_with_data_or_drop_passes(self):
        # независимая от разбора сверка по тексту upgrade(): прошедшие файлы не содержат опасных слов
        import re
        bad = re.compile(r"\bop\.(drop_|execute|alter_|rename|bulk|get_bind|get_context|batch|run_async)"
                         r"|\b(DELETE FROM|TRUNCATE|INSERT INTO|DROP |UPDATE \w+ SET)")
        passed = 0
        for p in sorted(VERSIONS.glob("*.py")):
            src = p.read_text(encoding="utf-8")
            if m.reasons(src):
                continue
            passed += 1
            body = src.split("def upgrade()")[1].split("def downgrade()")[0]
            self.assertIsNone(bad.search(body), p.name)
        self.assertGreaterEqual(passed, 50)


class Additive(unittest.TestCase):
    def ok(self, *lines, top=""):
        self.assertEqual(m.reasons(mig(*lines, top=top)), [], lines)

    def test_new_table_and_everything_on_it(self):
        self.ok(NEW,
                "op.create_index('ix', 't_new', ['n'], unique=True, postgresql_where=sa.text('n IS NOT NULL'))",
                "op.create_index('ix2', 't_new', [sa.text('n DESC')])",
                "op.create_unique_constraint('uq', 't_new', ['id', 'n'])",
                "op.create_check_constraint('ck', 't_new', 'n % 2 = 0')",
                "op.create_foreign_key('fk', 't_new', 'client', ['id'], ['id'], ondelete='CASCADE')",
                "op.add_column('t_new', sa.Column('z', sa.Text(), nullable=False))")

    def test_table_elements(self):
        self.ok("op.create_table('t_new',"
                " sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),"
                " sa.Column('c', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'), index=True, unique=True),"
                " sa.Column('j', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql')),"
                " sa.Column('a', postgresql.ARRAY(sa.String(8)), server_default=sa.text(\"'{}'\"), nullable=False),"
                " sa.Column('at', sa.DateTime(timezone=True), server_default=sa.func.now()),"
                " sa.CheckConstraint(r\"p ~ '^/[a-z\\d]+$' AND length(p) <= 200\", name='ck'),"
                " sa.ForeignKeyConstraint(['id', 'c'], ['x.id', 'x.c'], name='fk', ondelete='CASCADE'),"
                " sa.UniqueConstraint('c', 'j', name='uq'), sa.PrimaryKeyConstraint('id'), schema='finance')")

    def test_new_columns_of_existing_table(self):
        self.ok(COL, COL_DEF,
                "op.add_column('client', sa.Column('b', sa.Boolean(), server_default=sa.false(), nullable=False))",
                "op.add_column('client', sa.Column('t', sa.DateTime(timezone=True), server_default=sa.text('now()')))",
                "op.add_column('client', sa.Column('u', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL')))",
                "op.create_check_constraint('ck', 'client', \"x IS NULL OR x IN ('a', 'b;--')\")",
                "op.create_check_constraint('ck2', 'client', '(x IS NULL) = (y = 0) AND length(x) BETWEEN 1 AND 5')",
                "op.create_index('ix', 'client', ['x'], unique=True, postgresql_where=sa.text('x IS NOT NULL'))",
                "op.create_index('ix2', 'client', ['y'])",
                "op.add_column('client', sa.Column('v', sa.Uuid()))",
                "op.create_foreign_key('fk', 'client', 'app_user', ['v'], ['id'], ondelete='SET NULL')")

    def test_constants_and_type_helper(self):
        self.ok("op.add_column('client', sa.Column('x', _json(), nullable=True))",
                "op.create_check_constraint('ck', 'client', RULE)",
                top="RULE = 'x IS NULL'\n\n\ndef _json():\n    return sa.JSON()\n")


    def test_checks_that_accept_old_code_rows(self):
        cols = ("op.add_column('t', sa.Column('mode', sa.String(8), server_default='auto', nullable=False))",
                "op.add_column('t', sa.Column('by', sa.Uuid()))",
                "op.add_column('t', sa.Column('n', sa.Integer(), server_default=sa.text('5'), nullable=False))",
                "op.add_column('t', sa.Column('on', sa.Boolean(), server_default='false', nullable=False))",
                "op.add_column('t', sa.Column('at', sa.DateTime(), server_default=sa.func.now()))",
                "op.add_column('t', sa.Column('yes', sa.Boolean(), server_default=sa.true(), nullable=False))",
                "op.add_column('t', sa.Column('no', sa.Boolean(), server_default=sa.false(), nullable=False))")
        for cond in ("mode IN ('auto', 'hand')", "(mode = 'hand') = (by IS NOT NULL)", "n BETWEEN 1 AND 9 AND NOT by IS NOT NULL",
                     "MODE = 'auto'", "by ~ '^[a-z]\\\\d$'", "n NOT IN (1, 2) OR mode IS DISTINCT FROM 'auto'",
                     "mode IN ('ooo', NULL)", "n BETWEEN 5 AND 5", "NOT (NOT by = 'a')", "yes AND NOT no",
                     "by IS NULL OR length(mode) < 0", "btrim(lower(mode)) = 'auto' AND n >= 5 AND n <> 6"):
            self.ok(*cols, "op.create_check_constraint('ck', 't', \"%s\")" % cond)


class Manual(unittest.TestCase):
    def bad(self, *lines, top="", part=""):
        why = m.reasons(mig(*lines, top=top))
        self.assertEqual(len(why), 1, lines)
        self.assertIn(part, why[0], lines)

    def test_base_passes(self):
        # иначе проверки ниже проходили бы по посторонней причине
        self.assertEqual(m.reasons(mig(NEW, COL, COL_DEF)), [])

    def test_operations(self):
        for line in ("op.drop_table('client')", "op.drop_column('client', 'name')", "op.drop_index('ix')",
                     "op.drop_constraint('ck', 'client')", "op.alter_column('client', 'name', nullable=True)",
                     "op.rename_table('client', 'c')", "op.execute('CREATE TABLE z (id int)')",
                     "op.execute(\"UPDATE client SET x = 'a'\")", "op.execute('DELETE FROM client')",
                     "op.bulk_insert(sa.table('client'), [])", "op.get_bind().execute(sa.text('SELECT 1'))",
                     "op.get_bind()", "op.batch_alter_table('client')", "op.create_exclude_constraint('e', 'client')",
                     "op.create_table_comment('client', 'x')", "op.f('x')", "op.invoke(x)", "op.create_primary_key('pk',"
                     " 'client', ['x'])"):
            self.bad(NEW, COL, line)

    def test_new_table_does_not_open_drop(self):
        self.bad(NEW, "op.drop_table('t_new')", part="drop_table")

    def test_control_flow_and_tricks(self):
        for line in ("for t in ('a',): op.drop_table(t)", "if True: op.drop_table('client')", "x = op.drop_table",
                     "with op.get_context().autocommit_block(): pass", "getattr(op, 'drop_table')('client')",
                     "(lambda: op.drop_table('client'))()", "return op.drop_table('client')", "import os",
                     "[op.drop_table(t) for t in ('client',)]", "sa.text('x')", "op.create_table(*ARGS)",
                     "op.create_table('z', **{'if_not_exists': True})", "del op", "global op",
                     "op.create_table('z', sa.Column('id', op.drop_table('client')))",
                     "op.create_table('z', sa.Column('id', sa.Uuid(), comment=op.drop_table('client')))",
                     "op.create_table(f\"{op.drop_table('client')}\")", "op.create_table('z', if_not_exists=True)",
                     "op.create_table('z', prefixes=['TEMP'])", "op.create_table('z', sa.Column('id', sa.NullType()))",
                     "'text' + op.drop_table('client')"):
            self.bad(NEW, line)

    def test_module_level(self):
        for top in ("op.drop_table('client')\n", "import os\n", "from os import system as op\n", "op = None\n",
                    "import sqlalchemy as op\n", "from echo_api import models\n", "X = op.get_bind()\n",
                    "x: op.drop_table('client') = 1\n", "sa = 1\n", "if True:\n    pass\n", "class A:\n    pass\n",
                    "X = 1\nX = 2\n", "A = B = 1\n", "@op.drop_table\ndef _h():\n    return sa.Text()\n",
                    "def _h(x=op.drop_table('client')):\n    return sa.Text()\n",
                    "def _h():\n    return op.drop_table('client')\n",
                    "def _h():\n    op.drop_table('client')\n    return sa.Text()\n",
                    "def upgrade():\n    pass\n", "async def _h():\n    pass\n"):
            self.bad(NEW, top=top)

    def test_revision_fields(self):
        for a, b in (("= '0199'", "= None"), ("= '0199'", "= ('0198', '0199')"), ("depends_on: Union[str, Sequence[str], None] = None",
                     "depends_on = '0101'"), ("revision: str = '0200'\n", "")):
            src = mig(NEW)
            self.assertIn(a, src)
            self.assertTrue(m.reasons(src.replace(a, b, 1)), b)

    def test_existing_table_columns(self):
        for col in ("sa.Column('x', sa.Text(), nullable=False)", "sa.Column('x', sa.Text(), nullable=N)",
                    "sa.Column('x', sa.Text(), nullable=False, server_default=None)",
                    "sa.Column('x', sa.Uuid(), server_default=sa.text('gen_random_uuid()'))",
                    "sa.Column('x', sa.DateTime(), server_default=sa.text('clock_timestamp()'))",
                    "sa.Column('x', sa.Text(), server_default=sa.text(\"'a', DROP COLUMN name\"))",
                    "sa.Column('x', sa.Integer(), sa.Computed('id + 1'))", "sa.Column('x', sa.Integer(), sa.Identity())",
                    "sa.Column('x', sa.Integer(), primary_key=True)", "sa.Column('x', sa.Integer(), unique=True)",
                    "sa.Column('x', sa.Integer(), index=True)", "sa.Column('x', sa.Enum('a', name='e'))",
                    "sa.Column('x', sa.Uuid(), sa.ForeignKey('client.id', ondelete='CASCADE'))",
                    "sa.Column('x', sa.Integer(), sa.ForeignKey('client.id'), server_default='0')",
                    "sa.Column('x', sa.String(8, 'C'))", "sa.Column('x')"):
            self.bad("op.add_column('client', %s)" % col)

    def test_existing_table_constraints(self):
        for line in ("op.create_index('ix', 'client', ['name'])", "op.create_index('ix', 'client', ['x', 'name'])",
                     "op.create_index('ix', 'client', [sa.text('lower(name)')])",
                     "op.create_index('ix', 'client', ['y'], unique=True)",
                     "op.create_index('ix', 'client', ['x'], postgresql_where=sa.text(\"name = 'a'\"))",
                     "op.create_index('ix', 'client', ['x'], postgresql_nulls_not_distinct=True)",
                     "op.create_unique_constraint('uq', 'client', ['name'])",
                     "op.create_unique_constraint('uq', 'client', ['x', 'id'])",
                     "op.create_check_constraint('ck', 'client', 'x IS NULL OR name IS NOT NULL')",
                     "op.create_check_constraint('ck', 'client', 'true')",
                     "op.create_check_constraint('ck', 'client', 'x = pg_sleep(1)')",
                     "op.create_check_constraint('ck', 'client', '1 / y = 1')",
                     "op.create_check_constraint('ck', 'client', 'x IS NULL) , DROP COLUMN name, ADD CHECK (x IS NULL')",
                     "op.create_foreign_key('fk', 'client', 'app_user', ['owner_id'], ['id'])",
                     "op.create_foreign_key('fk', 'client', 'app_user', ['x'], ['id'], ondelete='CASCADE')",
                     "op.create_foreign_key('fk', 'client', 'app_user', ['x', 'id'], ['a', 'b'], ondelete='SET NULL')"):
            self.bad(COL, COL_DEF, line)

    def test_checks_that_reject_old_code_rows(self):
        # приемка PR 1250, Б1: на пустой таблице миграция проходит, вставки прежнего кода падают
        cols = ("op.add_column('t', sa.Column('x', sa.Text()))",
                "op.add_column('t', sa.Column('mode', sa.String(8), server_default='auto', nullable=False))",
                "op.add_column('t', sa.Column('n', sa.Integer(), server_default='5', nullable=False))",
                "op.add_column('t', sa.Column('b', sa.Boolean(), server_default='true', nullable=False))",
                "op.add_column('t', sa.Column('at', sa.DateTime(), server_default=sa.func.now()))",
                "op.add_column('t', sa.Column('num', sa.Numeric(), server_default='1.5'))",
                "op.add_column('t', sa.Column('yes', sa.Boolean(), server_default=sa.true()))",
                "op.add_column('t', sa.Column('no', sa.Boolean(), server_default=sa.false()))",
                "op.add_column('t', sa.Column('raw', sa.Text(), server_default=sa.text('5')))",
                "op.add_column('t', sa.Column('Owner_id', sa.Uuid()))", "op.add_column('t', sa.Column('user', sa.Text()))")
        self.assertEqual(m.reasons(mig(*cols)), [])
        for cond, part in (("x IS NOT NULL", "отвергнет"), ("mode IN ('ooo', 'ip')", "отвергнет"),
                           ("(mode = 'auto') = (x IS NOT NULL)", "отвергнет"), ("n > 5", "отвергнет"),
                           ("NOT b", "отвергнет"), ("n BETWEEN 6 AND NULL", "отвергнет"),
                           ("(n BETWEEN 1 AND NULL) IS TRUE", "отвергнет"),
                           ("yes = false", "отвергнет"), ("no", "отвергнет"), ("raw = 'a'", "raw не вычисляется"),
                           ("x IS NULL AND n BETWEEN 6 AND 9", "отвергнет"),
                           ("x IS DISTINCT FROM NULL", "отвергнет"), ("n NOT BETWEEN 1 AND 9", "отвергнет"),
                           ("Owner_id IS NULL", "Owner_id"), ("user IS NULL", "user"), ("USER IS NULL", "USER"),
                           ("at IS NOT NULL", "at не вычисляется"), ("num > 1", "num не вычисляется"),
                           ("mode > 'a'", "порядок"), ("mode <> 5", "разных типов"), ("mode ~ '^a'", "регулярное"),
                           ("n", "не логическое"), ("n AND b", "не логическое"), ("1 = 1", "нет новых"),
                           ("x IS NULL = b", "не разобрано"), ("n = 5 = b", "не разобрано"), ("n = 5.0", "не разобрано"),
                           ("lower(n) = '5'", "не от строки"), ("x IS NULL OR", "не разобрано"),
                           ("mode = 'a' 'b'", "не разобрано"), ("coalesce(x, 'a') = 'a'", "coalesce")):
            self.bad(*cols, "op.create_check_constraint('ck', 't', \"%s\")" % cond, part=part)

    def test_foreign_keys_that_block_old_code_deletes(self):
        for fk in ("sa.ForeignKey('client.id')", "sa.ForeignKey('client.id', ondelete='RESTRICT')",
                   "sa.ForeignKey('client.id', ondelete='NO ACTION')", "sa.ForeignKey('client.id', ondelete='SET DEFAULT')"):
            self.bad("op.create_table('z', sa.Column('c', sa.Uuid(), %s))" % fk, part="ON DELETE")
            self.bad("op.add_column('client', sa.Column('c', sa.Uuid(), %s))" % fk, part="ON DELETE")
        self.bad("op.create_table('z', sa.Column('c', sa.Uuid()), sa.ForeignKeyConstraint(['c'], ['client.id']))",
                 part="ON DELETE")
        self.bad(NEW, "op.create_foreign_key('fk', 't_new', 'client', ['id'], ['id'])", part="ON DELETE")

    def test_set_null_on_not_null_column(self):
        for line in ("op.create_table('z', sa.Column('c', sa.Uuid(), sa.ForeignKey('client.id', ondelete='SET NULL'),"
                     " nullable=False))",
                     "op.create_table('z', sa.Column('c', sa.Uuid(), sa.ForeignKey('client.id', ondelete='SET NULL'),"
                     " primary_key=True))",
                     "op.create_table('z', sa.Column('c', sa.Uuid(), sa.ForeignKey('client.id', ondelete='SET NULL')),"
                     " sa.PrimaryKeyConstraint('c'))",
                     "op.create_table('z', sa.Column('c', sa.Uuid(), nullable=False), sa.Column('d', sa.Uuid()),"
                     " sa.ForeignKeyConstraint(['c', 'd'], ['x.a', 'x.b'], ondelete='SET NULL'))",
                     "op.create_foreign_key('fk', 't_new', 'client', ['id'], ['id'], ondelete='SET NULL')"):
            self.bad(NEW, line, part="SET NULL при NOT NULL")
        self.bad(NEW, "op.add_column('t_new', sa.Column('q', sa.Uuid(), nullable=False))",
                 "op.create_foreign_key('fk', 't_new', 'client', ['q'], ['id'], ondelete='SET NULL')", part="NOT NULL")
        self.bad(NEW, "op.add_column('t_new', sa.Column('q', sa.Uuid(), sa.ForeignKey('client.id', ondelete='SET NULL'),"
                 " nullable=False))", part="NOT NULL")

    def test_foreign_key_on_new_column_with_default(self):
        # прежний код запишет значение по умолчанию, которого может не быть в чужой таблице
        self.bad(COL_DEF, "op.create_foreign_key('fk', 'client', 'app_user', ['y'], ['id'], ondelete='SET NULL')",
                 part="по умолчанию")

    def test_check_on_set_null_column(self):
        # приемка PR 1250, З8: удаление пользователя обнулит by, условие не выполнится, удаление не пройдет
        by = "sa.Column('by', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'))"
        pair = "(at IS NULL) = (BY IS NULL)"
        at = "sa.Column('at', sa.Date())"
        plain = ("op.create_table('z', %s, sa.Column('by', sa.Uuid()))" % at,
                 "op.create_foreign_key('fk', 'z', 'app_user', ['by'], ['id'], ondelete='SET NULL')")
        check = "op.create_check_constraint('ck', 'z', '%s')" % pair
        for lines in (("op.create_table('z', %s, %s, sa.CheckConstraint('%s'))" % (at, by, pair),),
                      ("op.create_table('z', %s, sa.Column('by', sa.Uuid()), sa.ForeignKeyConstraint(['by'],"
                       " ['app_user.id'], ondelete='SET NULL'), sa.CheckConstraint('%s'))" % (at, pair),),
                      ("op.add_column('z', %s)" % at, "op.add_column('z', %s)" % by, check),
                      (plain[0], check, plain[1]), (*plain, check)):
            self.bad(*lines, part="по колонке с ON DELETE SET NULL (by)")
        # уникальный индекс с условием или выражением: обнуленная колонка даст повтор
        for tail in ("['at'], unique=True, postgresql_where=sa.text('by IS NULL')",
                     "[sa.text('coalesce(by, at)')], unique=True"):
            self.bad(*plain, "op.create_index('ux', 'z', %s)" % tail, part="SET NULL (by)")
        self.bad("op.add_column('z', %s)" % at, "op.add_column('z', %s)" % by,
                 "op.create_index('ux', 'z', ['at'], unique=True, postgresql_where=sa.text('by IS NULL'))",
                 part="SET NULL (by)")
        for cond in ("z IS NOT NULL", "num_nulls(Z.*) = 0"):  # условие по всей строке
            self.bad(*plain, "op.create_check_constraint('ck', 'z', '%s')" % cond, part="SET NULL (by)")
        cascade = by.replace("SET NULL", "CASCADE")
        for lines in ((plain[0], plain[1].replace("SET NULL", "CASCADE"), check),
                      ("op.create_table('z', %s)" % at, "op.add_column('z', %s)" % cascade, check),
                      (*plain, "op.create_index('ix', 'z', [sa.text('coalesce(by, at)')],"
                               " postgresql_where=sa.text('by IS NULL'))"),
                      (*plain, "op.create_index('ux', 'z', ['at', 'by'], unique=True)")):
            self.assertEqual(m.reasons(mig(*lines)), [], lines)
        other = "op.create_check_constraint('ck', 'z', \"at > '2020-01-01' OR 'by' = 'x'\")"
        self.assertEqual(m.reasons(mig(*plain, other)), [])

    def test_text_parameter(self):
        # приемка PR 1250, З6: sa.text читает :слово как параметр, в базе окажется NULL
        self.bad("op.add_column('t', sa.Column('st', sa.Text(), server_default=':auto'))",
                 "op.create_check_constraint('ck', 't', \"st = ':auto'\")", part="SQL не разобран")
        self.bad("op.add_column('t', sa.Column('st', sa.Text(), server_default='\\\\:auto'))",
                 "op.create_check_constraint('ck', 't', \"st = '\\\\:auto'\")", part="SQL не разобран")
        self.bad("op.create_table('z', sa.Column('n', sa.Text()), sa.CheckConstraint('n = :n'))", part="SQL не разобран")
        self.assertEqual(m.reasons(mig(
            "op.create_table('z', sa.Column('n', sa.Text(), server_default=sa.text(\"'a:b'::text\")))")), [])

    def test_unique_on_new_column_with_default(self):
        # вторая вставка прежнего кода повторит значение по умолчанию
        self.bad(COL_DEF, "op.create_unique_constraint('uq', 'client', ['y'])", part="по умолчанию")

    def test_source_encoding(self):
        src = mig(NEW)
        self.assertEqual(m.reasons(("# coding: utf-8\n" + src).encode()), [])
        for name in ("raw_unicode_escape", "latin-1", "cp1251", "no-such-codec"):
            self.assertTrue(m.reasons(("# coding: %s\n" % name + src).encode()), name)
        hidden = "# coding: raw_unicode_escape\n" + src.replace("def upgrade() -> None:\n", (
            "def upgrade() -> None:\n    # \\u000a    op.drop_table('client')\n"))
        self.assertIn("кодировка", m.reasons(hidden.encode())[0])

    def test_same_name_in_other_schema_is_not_new(self):
        self.bad(NEW, "op.create_index('ix', 't_new', ['n'], schema='finance')")
        self.bad(COL, "op.create_index('ix', 'client', ['x'], schema='finance')")

    def test_order_matters(self):
        self.bad("op.create_index('ix', 't_new', ['n'])", NEW)

    def test_sql_text_cannot_escape(self):
        for sql in ("n > 0); DROP TABLE client; --", "n > 0 -- x", "n > 0 /* x */", "n = 'a", "n > 0) OR (n < 1",
                    "n = E'\\\\' OR n = '; DROP TABLE client; --'", "n = $$a$$", 'n = \\"a\\"', "n > (0"):
            self.bad("op.create_table('z', sa.Column('n', sa.Integer()), sa.CheckConstraint(\"%s\"))" % sql)

    def test_garbage(self):
        self.assertTrue(m.reasons("def upgrade(:"))
        self.assertTrue(m.reasons(""))
        self.assertTrue(m.reasons("\0"))
        self.assertTrue(m.reasons(HEAD))
        self.assertTrue(m.reasons("(" * 100000))

    def test_reason_is_one_line(self):
        why = m.reasons(mig("op.create_table('z', sa.Column('a', sa.Text(), nullable='x\\n::error::y'))"))
        self.assertEqual(len(why), 1)
        self.assertNotIn("\n", why[0])
        self.assertNotIn("\n", m.clean("a\n::error::b\r\x00"))


class Cli(unittest.TestCase):
    def test_exit_codes(self):
        run = lambda num: subprocess.run(  # noqa: E731
            [sys.executable, str(ROOT / "scripts" / "migration_gate.py"), str(next(VERSIONS.glob(num + "_*.py")))],
            capture_output=True, text=True)
        r = run("0103")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("только добавляющие", r.stdout)
        self.assertEqual(run("0101").returncode, 1)


if __name__ == "__main__":
    unittest.main()
