"""Точечная правка шапки файла страницы (Issue #1359): байты вне значения не меняются, непонятное отклоняется."""
import pytest

from echo_api.publishing import page_file as pf

KEYS = {"title": "title", "description": "description"}


def doc(head: str, body: str = "Текст статьи.\n\ntitle: не шапка\n") -> bytes:
    return ("---\n%s\n---\n\n%s" % (head, body)).encode()


FILES = {
    "двойные кавычки": doc(
        'title: "Старый \\"заголовок\\""\ndescription: "Старое описание"\npubDate: 2026-01-01\nupdated: 2026-01-02'),
    "одинарные": doc("title: 'Старый ''заголовок'''\ndescription: 'Старое'"),
    "без кавычек и комментарий": doc("title: Старый заголовок # черновик\ndescription:   Старое описание  "),
    "порядок и вложенное": doc(
        "tags:\n  - title: x\n  - y\nseo:\n  title: вложенный\ntitle: Старый\n\n# x: y\ndescription: С"),
    "список без отступа": doc("tags:\n- a\n- b\ntitle: Старый\ndescription: С"),
    "CRLF": doc("title: Старый\ndescription: С").replace(b"\n", b"\r\n"),
    "BOM": b"\xef\xbb\xbf" + doc("title: Старый\ndescription: С"),
    "без перевода строки в конце": doc("title: Старый\ndescription: С", "тело"),
    "черта в теле": doc("title: Старый\ndescription: С", "а\n\n---\n\ntitle: б\n"),
}


@pytest.mark.parametrize("name", FILES)
def test_only_the_two_values_change_and_rollback_returns_the_same_bytes(name):
    data = FILES[name]
    fields = pf.read(data, KEYS)
    new = {"title": pf.token_of("Новый: заголовок #1"), "description": pf.token_of("Новое описание")}
    out = pf.replace(data, KEYS, new)
    assert {k: f.value for k, f in pf.read(out, KEYS).items()} == {
        "title": "Новый: заголовок #1", "description": "Новое описание"}
    # все байты вне двух значений прежние: вырезаем значения из обоих файлов и сравниваем
    def rest(raw):
        text, got = raw.decode(), pf.read(raw, KEYS)
        for f in sorted(got.values(), key=lambda f: -f.start):
            text = text[:f.start] + "\x00" + text[f.end:]
        return text.encode()
    assert rest(out) == rest(data)
    changed = [i for i, (a, b) in enumerate(zip(data.split(b"\n"), out.split(b"\n"), strict=True)) if a != b]
    assert len(changed) == 2
    assert pf.replace(out, KEYS, {k: f.token for k, f in fields.items()}) == data


@pytest.mark.parametrize("head, code", [
    ("title: a\ntitle: b", "duplicate_key"),
    ("title: |\n  a", "unclear_value"),
    ("title: >-\n  a", "unclear_value"),
    ("title: a\n  продолжение", "unclear_value"),
    ("title: *ref", "unclear_value"),
    ("title: !!str a", "unclear_value"),
    ("title: {a: b}", "unclear_value"),
    ("title: a: b", "unclear_value"),
    ("title:", "unclear_value"),
    ('title: "a', "unclear_header"),
    ('title: "a" b', "unclear_header"),
    ('title: "a\\x41"', "unclear_value"),
    ('"title": a', "unclear_header"),
    ("просто текст", "unclear_header"),
    ("title: a\n...\nb: c", "unclear_header"),
    ("title: a\u2028b: c", "unclear_header"),
])
def test_ambiguous_header_is_refused(head, code):
    with pytest.raises(pf.PageFileError) as e:
        pf.read(doc(head), KEYS)
    assert e.value.code == code


@pytest.mark.parametrize("data, code", [
    (b"\xff\xfe", "not_utf8"), (b"", "no_header"), (b"title: a\n", "no_header"), (b"---\ntitle: a\n", "no_header"),
    (b"+++\ntitle = 1\n+++\n", "no_header"),
])
def test_file_without_header_is_refused(data, code):
    with pytest.raises(pf.PageFileError) as e:
        pf.read(data, KEYS)
    assert e.value.code == code


@pytest.mark.parametrize("data", [doc("title: a"), doc("x: 1\ntitle: a # b\ny: 2").replace(b"\n", b"\r\n")])
def test_missing_description_is_one_new_line_under_the_title(data):
    eol = b"\r\n" if b"\r" in data else b"\n"
    out = pf.replace(data, KEYS, {"title": '"b"', "description": '"x"'})
    lines = out.split(eol)
    at = next(i for i, line in enumerate(lines) if line.startswith(b"title"))
    assert lines[at].startswith(b'title: "b"') and lines.pop(at + 1) == b'description: "x"'
    assert eol.join(lines).replace(b'"b"', b"a", 1) == data
    assert pf.replace(out, KEYS, {"title": "a", "description": None}) == data


@pytest.mark.parametrize("head, tokens", [
    ("description: a", {"title": '"x"'}), ("title: a\ndescription: b", {"title": None}),
    ("title: a", {"description": None}),
    ("title: a", {"other": '"x"'}), ("description: a", {"title": None})])
def test_title_is_never_added_or_removed(head, tokens):
    with pytest.raises(pf.PageFileError) as e:
        pf.replace(doc(head), KEYS, tokens)
    assert e.value.code == "no_key"


@pytest.mark.parametrize("raw", ["", "  ", "a" * 201, 'a "b"', "a\\b", "<b>a</b>", "a {{ b }}", "a ${b}", "a\x00b",
                                 "a\u2028b", "a\u200bb", "a\u202eb", None, 5])
def test_bad_new_values_are_refused(raw):
    with pytest.raises(pf.PageFileError) as e:
        pf.normalize("title", raw)
    assert e.value.code == "bad_value"


def test_new_value_is_one_line():
    assert pf.normalize("title", "  Как  выбрать\nкухню: «таблица»  ") == "Как выбрать кухню: «таблица»"
