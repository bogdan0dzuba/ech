"""Пробный запрос к RouterAI (scripts/draft_trial.py): тот же путь, что на сервере, сеть подменена."""
import importlib.util
import json
from pathlib import Path

import pytest
from test_draft_pictures import drawing

from echo_api import ai_gateway

PATH = Path(__file__).resolve().parents[2] / "scripts" / "draft_trial.py"
SPEC = importlib.util.spec_from_file_location("draft_trial", PATH)
trial = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(trial)
GOOD = """**Скоро замер кухни, все готово?**

Освободите углы и снимите полки, чтобы рулетка легла вплотную к стене. Отметьте на листе трубы и розетки, запишите
модели техники. Стены еще будут выравнивать? Замер отложите: 2 сантиметра штукатурки меняют размер шкафа.

[Что еще проверить до замера]({{article_url}})"""


@pytest.fixture
def prices(monkeypatch):
    at = {"text": ai_gateway.Price("claude", 218e-6, 1089e-6), "image": ai_gateway.Price("gemini", 27e-6, 3270e-6)}
    monkeypatch.setattr(ai_gateway, "price", lambda key, fetcher=None: at["text"])
    monkeypatch.setattr(ai_gateway, "picture_price", lambda key, fetcher=None: at["image"])
    return at


def chat(text):
    said = json.dumps({"post": text, "invite": ""}, ensure_ascii=False)
    return lambda key, at, messages, limit: ai_gateway.Reply(said, 310)


def test_good_answers_are_saved(prices, tmp_path):
    lines, good = trial.trial("k", tmp_path, chat(GOOD), lambda key, at, prompt: (drawing(), 412))
    assert good and "Пост: 3.10 руб., годится" in lines and lines[-1].startswith("Картинка: 4.12 руб., годится")
    assert (tmp_path / "post.txt").read_text(encoding="utf-8").startswith("**Скоро")
    assert (tmp_path / "picture.jpg").exists()


def test_bad_answers_are_named(prices, tmp_path):
    lines, good = trial.trial("k", tmp_path, chat(GOOD + " Скидка 90 рублей"), lambda key, at, prompt: (b"x", 412))
    assert not good and lines[-2].startswith("Пост: 6.20 руб., отказ ")  # две попытки, как на сервере
    assert lines[-1] == "Картинка: 4.12 руб., отказ bad_answer"
    assert list(tmp_path.iterdir()) == []


def test_dear_run_is_not_started(prices, tmp_path):
    prices["image"] = ai_gateway.Price("gemini", 27e-6, 0.02)

    def never(*a):
        raise AssertionError("запрос ушел")
    lines, good = trial.trial("k", tmp_path, never, never)
    assert not good and "Запросов не было" in lines[-1]


def test_no_catalog_no_request(monkeypatch, tmp_path):
    def none(key, fetcher=None):
        raise ai_gateway.Unavailable("no_model")
    monkeypatch.setattr(ai_gateway, "price", none)
    lines, good = trial.trial("k", tmp_path)
    assert not good and "no_model" in lines[0]
