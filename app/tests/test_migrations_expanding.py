"""Эвристика, не доказательство: ловит явные удаления, переименования и NOT NULL без значения по умолчанию.
Решение 6: миграции только расширяющие. Выкат делает миграцию ДО переключения релиза при работающем старом коде,
а откат релиза возвращает старый код на новую схему, поэтому upgrade() не должен удалять и переименовывать.
Разрушительная миграция допускается только с комментарием `# destructive-ok: причина` внутри upgrade() и отдельным
разрешением владельца (решение 6)."""
import ast
import pathlib
import re

VERSIONS = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions"
BAD_CALLS = re.compile(r"^(drop_.*|alter_column|rename_table)$")
BAD_SQL = re.compile(r"\b(DROP|TRUNCATE|RENAME|ALTER\s+\S+\s+\S+\s+(DROP|ALTER|RENAME))\b", re.I)


def _violations(path: pathlib.Path) -> list[str]:
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    out: list[str] = []
    for fn in [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "upgrade"]:
        body = ast.get_source_segment(src, fn) or ""
        if "destructive-ok:" in body:
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if BAD_CALLS.match(node.func.attr):
                    out.append(f"{path.name}:{node.lineno}: op.{node.func.attr} в upgrade()")
                if node.func.attr == "add_column":
                    seg = ast.get_source_segment(src, node) or ""
                    if "nullable=False" in seg and "server_default" not in seg:
                        out.append(f"{path.name}:{node.lineno}: add_column NOT NULL без server_default")
                if node.func.attr == "execute":
                    for arg in node.args:
                        text = ast.get_source_segment(src, arg) or ""
                        if BAD_SQL.search(text):
                            out.append(f"{path.name}:{node.lineno}: разрушительный SQL в upgrade()")
    return out


def test_upgrade_is_expanding_only():
    found = [v for p in sorted(VERSIONS.glob("*.py")) for v in _violations(p)]
    assert not found, "Миграции должны быть расширяющими (решение 6):\n" + "\n".join(found)


def test_detector_catches_not_null_without_default(tmp_path):
    bad = tmp_path / "9997_nn.py"
    bad.write_text(
        "import sqlalchemy as sa\nfrom alembic import op\n\ndef upgrade():\n"
        "    op.add_column('t', sa.Column('x', sa.Text, nullable=False))\n"
    )
    assert len(_violations(bad)) == 1


def test_detector_catches_destructive(tmp_path):
    bad = tmp_path / "9999_bad.py"
    bad.write_text(
        "from alembic import op\n\ndef upgrade():\n"
        "    op.drop_column('t', 'c')\n"
        "    op.execute('ALTER TABLE t DROP COLUMN c')\n"
    )
    assert len(_violations(bad)) == 2
    ok = tmp_path / "9998_ok.py"
    ok.write_text(
        "from alembic import op\n\ndef upgrade():\n"
        "    # destructive-ok: разрешено владельцем\n"
        "    op.drop_column('t', 'c')\n"
    )
    assert _violations(ok) == []
