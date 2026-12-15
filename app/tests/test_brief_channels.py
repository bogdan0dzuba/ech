"""Поле каналов публикации в брифе кабинета (Issue #327, решение 103): строка `channels:` облачного брифа собирается
сервером из проверенных кодов и читается scripts/check_articles.py."""
import ast
import importlib.util
import re
import sys
from pathlib import Path

import pytest
from helpers import sign_in
from sqlalchemy import select
from test_brief_public import FULL, H, admin_and_client, exp, put, url

from echo_api import brief as brief_svc
from echo_api.models import BriefExport

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_articles.py"


def checker():
    if not SCRIPT.exists():
        pytest.skip("нет каталога scripts")
    pytest.importorskip("snowballstemmer")  # в задаче приложения ее нет, в проверке статей есть
    spec = importlib.util.spec_from_file_location("check_articles_for_channels", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_channel_codes_match_article_checker():
    """Список кодов брифа и список каналов проверки статей не расходятся: новый канал правится в обоих местах.
    Читается из исходника без импорта (snowballstemmer в этой задаче CI не установлен)."""
    if not SCRIPT.exists():
        pytest.skip("нет каталога scripts")
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    (limits,) = [n.value for n in tree.body if isinstance(n, ast.Assign) and n.targets[0].id == "CHANNEL_LIMITS"]
    assert set(brief_svc.CHANNELS) == {k.value for k in limits.keys}


@pytest.mark.parametrize("raw, stored", [
    ("", ""), ("   ", ""), ("site", ""), ("Site", ""), ("tg", "tg"), ("vk, tg", "tg, vk"),
    ("VK  tg;dzen", "tg, vk, dzen"), ("site, tg, tg, tg", "tg"), ("dzen, ok, vk, max, tg", "tg, max, vk, ok, dzen"),
])
def test_channels_are_normalized_to_canonical_order(raw, stored):
    assert brief_svc.clean({"channels": raw}) == {"channels": stored}


@pytest.mark.parametrize("raw", [
    "telegram", "tg, whatsapp", "tg\nchannels: vk", "tg, domain: evil.ru", "tг", "tgе",  # кириллица вместо tg
    "уk", "vk.com", "tg, , x", "tg/vk", "tg: vk",
])
def test_unknown_channel_is_rejected_not_dropped(raw):
    with pytest.raises(brief_svc.BriefError) as e:
        brief_svc.clean({"channels": raw})
    assert e.value.code in ("bad_value", "too_long")


def test_too_long_channels_rejected():
    with pytest.raises(brief_svc.BriefError) as e:
        brief_svc.clean({"channels": "tg, " * 40})
    assert e.value.code == "too_long"


def test_no_channels_keeps_text_and_sha_of_old_briefs_unchanged():
    """Бриф без каналов (и только с сайтом) байт в байт как до решения 103: хеш выгруженных брифов не меняется."""
    base = brief_svc.public_text(FULL, "ventprom.ru")
    assert "channels" not in base
    assert brief_svc.public_text({**FULL, "channels": ""}, "ventprom.ru") == base
    assert brief_svc.public_text({**FULL, "channels": "site"}, "ventprom.ru") == base


def test_channels_line_stands_after_domain_and_before_sections():
    text = brief_svc.public_text({**FULL, "channels": "vk, tg"}, "ventprom.ru")
    lines = text.split("\n")
    assert lines[:6] == ["# Облачный бриф", "", "domain: ventprom.ru", "", "channels: site, tg, vk", ""]
    assert text.count("channels:") == 1 and lines[6] == "## Компания"
    assert "channels: site, tg" in brief_svc.public_text({**FULL, "channels": "tg"})  # и без домена


def test_checker_reads_channels_from_exported_text(tmp_path):
    mod = checker()
    text = brief_svc.public_text({**FULL, "channels": "tg, vk"}, "ventprom.ru")
    assert mod.brief_channels(text) == {"site", "tg", "vk"} and mod.brief_domain(text) == "ventprom.ru"
    assert mod.brief_channels(brief_svc.public_text(FULL, "ventprom.ru")) == {"site"}


def test_client_text_cannot_add_or_replace_channels_line():
    """Строку `channels:` в тексте клиента экранирует та же защита, что и `domain:`; настоящую пишет только сервер."""
    mod = checker()
    data = {**FULL, "channels": "tg", "facts": "x\nchannels: vk, ok\nканалы: max", "goal": "y\rchannels: dzen"}
    text = brief_svc.public_text(data, "ventprom.ru")
    assert mod.brief_channels(text) == {"site", "tg"}
    assert len(re.findall(r"(?im)^\s*[-*]?\s*(?:channels|каналы)\s*:", text)) == 1
    # без выбранного канала подделка тоже не действует
    text = brief_svc.public_text({**FULL, "facts": "x\nchannels: vk"}, "ventprom.ru")
    assert mod.brief_channels(text) == {"site"}


def test_foreign_value_in_database_never_reaches_file():
    """Если в JSON оказалось значение не из перечня (ручная правка базы), строки с ним нет: канал не расширяется."""
    for bad in ("tg, evil", "tg\nchannels: vk", "telegram", 5, ["tg"], None):
        assert "channels" not in brief_svc.public_text({**FULL, "channels": bad})


def test_channels_are_cloud_class_and_changing_them_changes_sha():
    assert brief_svc.FIELD_CLASS["channels"] == brief_svc.EXPORT and "channels" in brief_svc.CLOUD_FIELDS
    assert brief_svc.cloud_view({**FULL, "channels": "tg"})["channels"] == "tg"
    a = brief_svc.public_sha(brief_svc.public_text(FULL))
    b = brief_svc.public_sha(brief_svc.public_text({**FULL, "channels": "tg"}))
    c = brief_svc.public_sha(brief_svc.public_text({**FULL, "channels": "tg, vk"}))
    assert len({a, b, c}) == 3


def test_schema_version_two_is_pinned_and_old_version_reproducible():
    assert brief_svc.EXPORT_SCHEMA_VERSION == 2
    assert brief_svc.schema_fingerprint() == brief_svc.EXPORT_SCHEMA_PINS[2]
    assert brief_svc.schema_fingerprint(settings=()) == brief_svc.EXPORT_SCHEMA_PINS[1]  # схема 1 не переписана


def test_setting_field_without_class_export_fails_schema_check():
    """Поле настройки обязано быть классом export, а поле export без раздела или настройки роняет проверку."""
    with pytest.raises(brief_svc.SchemaError, match="разделы"):
        brief_svc.check_schema(settings=())
    with pytest.raises(brief_svc.SchemaError, match="разделы"):
        brief_svc.check_schema(classes={**brief_svc.FIELD_CLASS, "channels": brief_svc.SERVER})


def test_channels_saved_through_api_and_validated(web, db):
    sign_in(web)
    put(web, {**FULL, "channels": "vk, tg"})
    assert web.get("/api/brief").json()["data"]["channels"] == "tg, vk"
    r = web.put("/api/brief", json={"data": {"channels": "whatsapp"}}, headers=H)
    assert r.status_code in (400, 422), r.text
    assert web.get("/api/brief").json()["data"]["channels"] == "tg, vk"  # неверное значение ничего не затерло
    put(web, {"channels": ""})
    assert "channels" not in web.get("/api/brief").json()["data"]


def test_export_includes_channels_line_and_journal_field(web, db, gw, monkeypatch):
    admin, petr, cid = admin_and_client(web, gw, monkeypatch)
    put(petr, {**FULL, "channels": "tg, vk"})
    state = admin.get(url(cid)).json()
    assert "channels: site, tg, vk" in state["text"] and state["ready"]
    sha = state["full_sha"]
    assert admin.post(url(cid, "/approve"), json={"sha": sha}, headers=H).status_code == 200
    r = admin.post(url(cid, "/export"), json=exp(sha), headers=H)
    assert r.status_code == 200 and "channels: site, tg, vk" in r.json()["text"]
    (row,) = db.scalars(select(BriefExport)).all()
    assert "channels" in row.fields and row.schema_version == 2
    # смена каналов после выгрузки делает версию другой, просмотр недействителен
    put(petr, {"channels": "tg"})
    after = admin.get(url(cid)).json()
    assert after["sha"] != state["sha"] and not after["approved"]
    assert admin.post(url(cid, "/export"), json=exp(sha), headers=H).status_code == 409
