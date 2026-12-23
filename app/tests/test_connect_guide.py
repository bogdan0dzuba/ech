"""Инструкции клиенту на echo-ai.tech (site/lib/connect-guide.mjs) говорят словами настоящей страницы /access-link."""
import re
from pathlib import Path

from echo_api.access_page import page

ROOT = Path(__file__).resolve().parents[2]
GUIDE = (ROOT / "site/lib/connect-guide.mjs").read_text(encoding="utf-8")
CABINET = (ROOT / "web/src/connectGuide.ts").read_text(encoding="utf-8")
PLUGIN = (ROOT / "app/echo_api/assets/wp-plugin/echo-ai-connect/echo-ai-connect.php").read_text(encoding="utf-8")
# кнопки самого WordPress: наших слов в них нет
WORDPRESS = {"Установить", "Активировать плагин"}
GITHUB = {"Save"}  # кнопка настроек приложения на GitHub, страница клиента называет ее так же


def test_buttons_named_in_guides_exist_on_the_client_page():
    code = "\n".join(line for line in GUIDE.splitlines() if not line.startswith("//"))
    named = set(re.findall(r"«([^»]+)»", code)) - WORDPRESS - GITHUB
    html = page().body.decode()
    assert all(f"«{name}»" in html for name in GITHUB)
    assert "'Подключить ' + service.name" in html and "{name:'Google'" in html
    assert "submit_button('Разрешить')" in PLUGIN
    shown = {name for name in named if f"'{name}'" in html} | {"Подключить Google", "Разрешить"}
    assert len(named) >= 8 and named <= shown, named - shown


def test_tilda_path_repeats_the_steps_of_the_client_page():
    from echo_api.access_site import CODE_STEPS

    path = re.search(r"path: \[([^\]]+)\]", GUIDE).group(1)
    steps, seen = [text.lower() for text in CODE_STEPS["tilda"]], set()
    for item in re.findall(r"'([^']+)'", path):
        stem = item.lower()
        for word, said in (("вставить", "вставьте"), ("сохранить", "сохраните"), ("опубликовать", "опубликуйте")):
            stem = stem.replace(word, said)
        where = {i for i, text in enumerate(steps) if stem in text}
        assert where, item
        seen |= where
    assert seen == set(range(len(steps)))  # шаг страницы в инструкции не потерян
    assert "ничего не удаляя" in path  # в HEAD бывают чужие коды


def test_cabinet_links_only_to_existing_guides():
    kinds = re.search(r"type GuideKind = ([^;]+);", CABINET).group(1)
    assert set(re.findall(r'"(\w+)"', kinds)) == set(re.findall(r"kind: '(\w+)'", GUIDE))
    assert "/podklyuchenie/${guideKind(channel)}/" in CABINET and "path: `/podklyuchenie/${g.kind}/`" in GUIDE
