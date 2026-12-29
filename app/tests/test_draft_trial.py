"""Пробный запрос к RouterAI (scripts/draft_trial.py): тот же путь, что на сервере, подменены только сеть и цены."""
import base64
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
KEY = "sk-secret-key"
GOOD = """**Скоро замер кухни, все готово?**

Освободите углы и снимите полки, чтобы рулетка легла вплотную к стене. Отметьте на листе трубы и розетки, запишите
модели техники. Стены еще будут выравнивать? Замер отложите: 2 сантиметра штукатурки меняют размер шкафа.

[Что еще проверить до замера]({{article_url}})"""
IMAGE = "data:image/png;base64," + base64.b64encode(drawing()).decode()


def post_answer(text=GOOD, invite="", tokens=300, end="stop"):
    said = json.dumps({"post": text, "invite": invite}, ensure_ascii=False)
    return {"choices": [{"finish_reason": end, "message": {"content": said}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": tokens}}


def picture_answer(url=IMAGE, tokens=1290, **usage):
    return {"choices": [{"finish_reason": "stop", "message": {"content": "", "images": [{"image_url": {"url": url}}]}}],
            "usage": {"prompt_tokens": 200, "completion_tokens": tokens, **usage}}


@pytest.fixture
def prices(monkeypatch):
    at = {"text": ai_gateway.Price("claude", 218e-6, 1089e-6), "image": ai_gateway.Price("gemini", 27e-6, 3270e-6)}
    monkeypatch.setattr(ai_gateway, "price", lambda key, fetcher=None: at["text"])
    monkeypatch.setattr(ai_gateway, "picture_price", lambda key, fetcher=None: at["image"])
    return at


def go(tmp_path, *answers):
    """(годится ли, строки отчета, сколько запросов ушло)."""
    left, lines, sent = list(answers), [], []

    def post(host, path, headers, body, **kw):
        sent.append(body["model"])
        got = left.pop(0)
        if isinstance(got, Exception):
            raise got
        return got
    good = trial.trial(KEY, tmp_path, lines.append, post)
    assert KEY not in "\n".join(lines)
    return good, lines, sent


def test_good_answers_are_saved(prices, tmp_path):
    good, lines, sent = go(tmp_path, post_answer(), picture_answer(cost=4.5))
    assert good and sent == ["claude", "gemini"] and "Пост: 0.55 руб., годится" in lines
    assert lines[-1] == "Картинка: 4.50 руб., годится" and "рублей 4.5" in lines[-2]
    assert (tmp_path / "post.txt").read_text(encoding="utf-8").startswith("**Скоро")
    assert (tmp_path / "picture.jpg").exists() and not any("приглашение" in line for line in lines)


@pytest.mark.parametrize("answers,said", [
    ([post_answer(GOOD + " Скидка 90 рублей")] * 2 + [picture_answer()], "Пост: 1.10 руб., отказ "),
    ([post_answer(end="length"), picture_answer()], "конец ответа 'length'"),
    ([post_answer(), picture_answer("https://evil.example/x.png")], "адрес начинается с 'https://evil.example/x.png'"),
    ([post_answer(), picture_answer("data:image/png;base64,eA==")], "Картинка: 4.23 руб., отказ bad_answer"),
])
def test_one_bad_answer_is_enough(prices, tmp_path, answers, said):
    good, lines, _ = go(tmp_path, *answers)
    assert not good and any(said in line for line in lines)


@pytest.mark.parametrize("answers,what", [
    ([post_answer(tokens=60_000), picture_answer()], "Пост"),
    ([post_answer(), picture_answer(tokens=9000)], "Картинка")])
def test_answer_dearer_than_the_quote_forbids_the_switch(prices, tmp_path, answers, what):
    """Модель не соблюла предел токенов: сервер занимает под просьбу меньше, чем она стоит."""
    good, lines, _ = go(tmp_path, *answers)
    assert not good
    assert [line for line in lines if "дороже расчета" in line] == [what + ": дороже расчета, включать нельзя"]


HARD_GOOD = """**Как открыть подрядчику кабинет Вебмастера и не отдать пароль**

Добавьте сайт из аккаунта компании и подтвердите права сами. Подрядчика пригласите отдельным пользователем с меньшим
доступом: пароль ему не нужен. Запишите, кому что открыто, и уберите лишних, когда договор закончится.

[Читать статью]({{article_url}})"""


def test_only_text_asks_twice_and_keeps_every_reply(prices, tmp_path):
    bad = HARD_GOOD.replace("Добавьте", "Это бесплатный сервис. Добавьте")
    lines, left = [], [post_answer(bad), post_answer(HARD_GOOD), post_answer(HARD_GOOD)]
    assert trial.trial(KEY, tmp_path, lines.append, lambda *a, **kw: left.pop(0), only_text=True) and left == []
    assert any("отклоненные ответы: ad " in line for line in lines) and not any("Картинка" in line for line in lines)
    assert "бесплатный" in (tmp_path / "answer-1.txt").read_text(encoding="utf-8")
    assert (tmp_path / "answer-3.txt").exists() and (tmp_path / "post-2.txt").exists()
    assert not any("бесплатный" in line for line in lines)


def test_only_text_one_bad_post_of_two_is_a_failure(prices, tmp_path):
    bad, lines = post_answer(HARD_GOOD.replace("Добавьте", "Это бесплатный сервис. Добавьте")), []
    left = [bad, bad, post_answer(HARD_GOOD)]
    assert not trial.trial(KEY, tmp_path, lines.append, lambda *a, **kw: left.pop(0), only_text=True) and left == []


def test_only_text_limit_counts_both_posts(prices, tmp_path, monkeypatch):
    lines = []
    trial.trial(KEY, tmp_path, lines.append, lambda *a, **kw: post_answer(HARD_GOOD), only_text=True)
    one = round(float(lines[0].split("расчет до ")[1].split()[0]) * 100)
    monkeypatch.setattr(trial, "MAX_KOP", 2 * one - 1)
    assert not trial.trial(KEY, tmp_path, lines.append, lambda *a, **kw: pytest.fail("запрос ушел"), only_text=True)
    assert "Запросов не было" in lines[-1]


def test_what_the_gateway_said(prices, tmp_path):
    good, lines, _ = go(tmp_path, post_answer(invite="Пишите нам"), {**picture_answer(), "usage": None})
    assert good and any("стоимость не назвал" in line for line in lines)
    assert any("приглашение" in line for line in lines)


def test_paid_part_stays_in_the_report_after_a_crash(prices, tmp_path):
    lines = []

    def post(*a, **kw):
        if any(line.startswith("Пост: 0.55") for line in lines):
            raise EOFError
        return post_answer()
    with pytest.raises(EOFError):
        trial.trial(KEY, tmp_path, lines.append, post)
    assert lines[-1] == "Пост: 0.55 руб., годится"


def test_dear_run_is_not_started(prices, tmp_path):
    good, lines, sent = go(tmp_path, post_answer(), picture_answer())
    most = [float(line.split("расчет до ")[1].split()[0]) for line in lines[:2]]
    assert good and sent and most[0] > 9  # расчет поста на две попытки, как у сервера
    prices["image"] = ai_gateway.Price("gemini", 27e-6, 0.012)  # 24 рубля: с постом выше предела, без него нет
    good, lines, sent = go(tmp_path)
    assert not good and sent == [] and "Запросов не было" in lines[-1]


def test_no_catalog_no_request(monkeypatch, tmp_path):
    def none(key, fetcher=None):
        raise ai_gateway.Unavailable("no_model")
    monkeypatch.setattr(ai_gateway, "price", none)
    good, lines, sent = go(tmp_path)
    assert not good and "no_model" in lines[0] and sent == []


@pytest.mark.parametrize("key,good,code,only", [("", True, 1, []), (KEY, True, 0, []), (KEY, False, 1, []),
                                                (KEY, True, 0, ["--only", "text"])])
def test_exit_code(monkeypatch, tmp_path, capsys, key, good, code, only):
    monkeypatch.setenv("AI_KEY", key)
    monkeypatch.setattr("sys.argv", ["draft_trial.py", "--out", str(tmp_path / "out"), *only])
    asked = []

    def fake(used, out, say, only_text):
        assert only_text == bool(only)
        asked.append(used)
        say("строка")
        return good
    monkeypatch.setattr(trial, "trial", fake)
    assert trial.main() == code and asked == ([key] if key else [])
    if key:
        assert (tmp_path / "out" / "report.md").read_text(encoding="utf-8") == "- строка\n"
    assert KEY not in capsys.readouterr().out
