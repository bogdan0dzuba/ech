#!/usr/bin/env python3
"""Пробный запрос переделки черновика и картинки к RouterAI до включения у клиентов (решения 1929 и 1942).

  AI_KEY=... python3 scripts/draft_trial.py --out <каталог>

Запускает workflow draft-trial.yml, только с main. Идет тем же кодом, что сервер: каталог цен, предел цены, запрос,
проверка ответа, перекодирование картинки. Компания, статья и просьбы выдуманы: данных клиентов и базы нет, никуда не
публикуется.
Наибольшая стоимость считается до запросов: выше MAX_KOP запуск ничего не тратит. Ключ и сырой ответ не печатаются.
Код 0: текст и картинка годятся; 1: что-то из них не годится, причина в отчете.
"""
import argparse
import os
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from echo_api import ai_gateway, labels  # noqa: E402
from echo_api.publishing import pictures, rewrite  # noqa: E402
from echo_api.publishing.marker import ARTICLE_URL_MARK  # noqa: E402

MAX_KOP = 3000  # 30 рублей на весь запуск
TITLE = "Как подготовить кухню к замеру"
ARTICLE = """Замерщик приезжает один раз, поэтому подготовьте кухню заранее.

Снимите со стен полки и освободите углы: рулетка должна лечь вплотную к стене. Проверьте, где проходят трубы и стоят
розетки, и отметьте их на листе. Если пол или стены еще будут выравнивать, замер лучше отложить: 2 сантиметра штукатурки
меняют размер шкафа.

Запишите модели техники. Холодильнику нужен зазор для воздуха, вытяжке место для трубы."""
POST = """**Замер кухни пройдет быстрее, если подготовиться**

Освободите углы и снимите полки: рулетка должна лечь вплотную к стене. Отметьте на листе трубы и розетки, запишите
модели техники. Если стены еще будут выравнивать, замер отложите: 2 сантиметра штукатурки меняют размер шкафа.

[Что еще проверить до замера](%s)""" % ARTICLE_URL_MARK
ASK = "Сделайте короче и начните с вопроса читателю"
PICTURE = "Светлая кухня без верхних шкафов, на столе рулетка и лист бумаги с чертежом"


def text_job(price: ai_gateway.Price) -> rewrite.Job:
    """То же, что rewrite.start собирает из базы: просьба, статья и черновик без брифа."""
    art, names = SimpleNamespace(title=TITLE, meta_description="", body_md=ARTICLE), labels.Labels()
    wish, _ = rewrite.clean_ask(ASK, names)
    messages, longest, draft = rewrite.POST.request(art, "tg", wish, POST, {"to_dzen": False}, "", names)
    known = "\n".join([TITLE, ARTICLE, POST, wish])
    return rewrite.Job(uuid.uuid4(), "tg", price, messages, rewrite.TRIES, POST, known, (), None,
                       longest, rewrite.POST.max_tokens, names, frozenset(labels.Labels.private(draft)))


def rub(kop: int) -> str:
    return "%.2f руб." % (kop / 100)


def trial(key: str, out: Path, chat=ai_gateway.chat, draw=ai_gateway.picture, fetcher=None) -> tuple[list[str], bool]:
    """(строки отчета, все ли годится)."""
    try:
        text, image = ai_gateway.price(key, fetcher=fetcher), ai_gateway.picture_price(key, fetcher=fetcher)
    except ai_gateway.Unavailable as e:
        return ["Каталог RouterAI не назвал модель или цену: %s. Запросов не было." % e], False
    job = text_job(text)
    prompt = pictures.prompt_of(SimpleNamespace(title=TITLE), PICTURE)
    chars = sum(len(m["content"]) for m in job.messages) + 2 * job.max_tokens + 2000
    most = text.quote(chars, job.max_tokens) * job.tries + image.quote(len(prompt), ai_gateway.PICTURE_TOKENS)
    lines = [*("%s: %s, %.0f и %.0f руб. за миллион токенов." % (what, at.model, at.tokens_in * 1e6,
                                                                  at.tokens_out * 1e6)
               for what, at in (("Текст", text), ("Картинка", image))),
             "Наибольшая стоимость запуска: %s" % rub(most)]
    if most > MAX_KOP:
        return [*lines, "Это выше предела %s Запросов не было." % rub(MAX_KOP)], False
    got = rewrite.run(key, job, chat)
    lines.append("Пост: %s, %s" % (rub(got.cost), "отказ " + got.error if got.error else "годится"))
    if got.body is not None:
        (out / "post.txt").write_text(got.body + "\n", encoding="utf-8")
    data, error, cost = pictures.run(key, pictures.Job(uuid.uuid4(), pictures.POST, image, prompt), draw)
    verdict = "отказ " + error if error else "годится, %d КБ" % (len(data or b"") // 1024)
    lines.append("Картинка: %s, %s" % (rub(cost), verdict))
    if data is not None:
        (out / "picture.jpg").write_bytes(data)
    return lines, got.error is None and error is None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    out = parser.parse_args().out
    key = os.environ.get("AI_KEY", "").strip()
    if not key:
        print("::error::не задан секрет router_ai_ru")
        return 1
    out.mkdir(parents=True, exist_ok=True)
    lines, good = trial(key, out)
    report = "\n".join("- " + line for line in lines)
    print(report)
    (out / "report.md").write_text(report + "\n", encoding="utf-8")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
