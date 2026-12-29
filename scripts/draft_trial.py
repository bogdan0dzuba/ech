#!/usr/bin/env python3
"""Пробный запрос переделки черновика и картинки к RouterAI до включения у клиентов (решения 1929 и 1942).

  AI_KEY=... python3 scripts/draft_trial.py --out <каталог> [--only text]

Запускает workflow draft-trial.yml, только с main. Идет тем же кодом, что сервер: каталог цен, предел цены, запрос,
проверка ответа, перекодирование картинки. Компания, статья и просьбы выдуманы: данных клиентов и базы нет, никуда не
публикуется.
Наибольшая стоимость считается до запросов: выше MAX_KOP запуск ничего не тратит. Ключ и содержимое ответа не
печатаются: сами ответы лежат в каталоге (answer-1.txt и дальше), по ним видно, за что ответ отклонен.
--only text: без картинки, два раза пост к статье о сервисе с рекламными словами в самой статье, он дается труднее.
Код 0: текст и картинка годятся и не дороже расчета; 1: нет, причина в отчете.
"""
import argparse
import os
import sys
import uuid
from functools import partial
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from echo_api import ai_gateway, labels  # noqa: E402
from echo_api.ai_probe_live import _dict, _list, post_json  # noqa: E402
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
HARD_TITLE = "Кабинет Вебмастера: как добавить сайт и дать доступ"
HARD_ARTICLE = """Добавьте сайт из аккаунта компании и подтвердите права сами. Подрядчика пригласите потом.

Кабинет Вебмастера это бесплатный сервис для владельцев сайтов: в нем видно, по каким запросам приходят люди.

## Как подтвердить права

| Способ | Где настраивается |
|---|---|
| Запись DNS | У регистратора домена, например для example.com |
| Файл в корне сайта | В файлах сайта рядом с robots.txt |

Запись DNS начинает действовать через два-три дня. Не удаляйте файл или запись после проверки.

## Как дать доступ подрядчику

Приглашает только владелец. Полный пользователь видит все отчеты, ограниченный только смотрит. Начинайте с меньшего
доступа, повышайте под конкретную задачу. Когда договор закончится, уберите подрядчика из списка.

Если отчеты некому разбирать, запросите бесплатный аудит сайта на [главной странице](https://example.com/)."""
HARD_POST = """Кабинет Вебмастера: как добавить сайт и дать доступ

Добавьте сайт из аккаунта компании и подтвердите права на него сами. Подрядчика затем пригласите как пользователя с \
нужным уровнем доступа. Свой пароль передавать не нужно. Так вы остаетесь владельцем и можете убрать подрядчика, когда \
работа закончится.

Запишите, кому и какой доступ выдан, и пересмотрите список по окончании договора.

В статье
- Как подтвердить права
- Как дать доступ подрядчику

[Читать статью](%s)""" % ARTICLE_URL_MARK
HARD_ASK = "Сделай пост короче и проще, без списка разделов."
PICTURE = "Светлая кухня без верхних шкафов, на столе рулетка и лист бумаги с чертежом"


EASY, HARD = (TITLE, ARTICLE, POST, ASK, False), (HARD_TITLE, HARD_ARTICLE, HARD_POST, HARD_ASK, True)


def text_job(price: ai_gateway.Price, case: tuple = EASY) -> rewrite.Job:
    """То же, что rewrite.start собирает из базы: просьба, статья и черновик без брифа."""
    title, article, post, ask, to_dzen = case
    art, names = SimpleNamespace(title=title, meta_description="", body_md=article), labels.Labels()
    wish, _ = rewrite.clean_ask(ask, names)
    messages, longest, draft = rewrite.POST.request(art, "tg", wish, post, {"to_dzen": to_dzen, "room": 0}, "", names)
    known = "\n".join([title, article, post, wish])
    return rewrite.Job(uuid.uuid4(), "tg", price, messages, rewrite.TRIES, post, known, (), None,
                       longest, rewrite.POST.max_tokens, names, frozenset(labels.Labels.private(draft)))


def rub(kop: int) -> str:
    return "%.2f руб." % (kop / 100)


def said(data) -> str:
    """Что назвал шлюз, одной строкой без содержимого ответа: по ней видна причина отказа и настоящая цена."""
    data = _dict(data)
    choice, usage = _dict((_list(data.get("choices")) or [None])[0]), _dict(data.get("usage"))
    images = _list(_dict(choice.get("message")).get("images"))
    url = _dict(_dict((images or [None])[0]).get("image_url")).get("url")
    paid = ["%s %s" % (name, usage[key]) for name, key in (
        ("токенов на входе", "prompt_tokens"), ("на выходе", "completion_tokens"), ("рублей", "cost"))
        if isinstance(usage.get(key), (int, float))]
    end = ascii(choice.get("finish_reason"))[:30]
    return "шлюз: %s; конец ответа %s; картинок %d%s" % (
        ", ".join(paid) or "стоимость не назвал, берем наибольшую", end, len(images),
        ", адрес начинается с %s" % ascii(url[:30]) if isinstance(url, str) else "")


def trial(key: str, out: Path, say, post=post_json, fetcher=None, only_text: bool = False) -> bool:
    """Все ли годится. say(строка) пишет отчет сразу: при сбое посередине уже потраченное в нем есть."""
    replies = 0

    def heard(*a, **kw):
        nonlocal replies
        data = post(*a, **kw)
        say(said(data))
        text = _dict(_dict((_list(_dict(data).get("choices")) or [None])[0]).get("message")).get("content")
        if isinstance(text, str) and text:
            replies += 1
            (out / ("answer-%d.txt" % replies)).write_text(text + "\n", encoding="utf-8")
        return data
    try:
        text, image = ai_gateway.price(key, fetcher=fetcher), ai_gateway.picture_price(key, fetcher=fetcher)
    except ai_gateway.Unavailable as e:
        say("Каталог RouterAI не назвал модель или цену: %s. Запросов не было." % e)
        return False
    jobs = [text_job(text, HARD), text_job(text, HARD)] if only_text else [text_job(text)]
    prompt = pictures.prompt_of(SimpleNamespace(title=TITLE), pictures.Wish(PICTURE))
    chars = [sum(len(m["content"]) for m in job.messages) + 2 * job.max_tokens + 2000 for job in jobs]
    most = [text.quote(n, job.max_tokens) * job.tries for n, job in zip(chars, jobs)]
    picture_most = 0 if only_text else image.quote(len(prompt), ai_gateway.PICTURE_TOKENS)
    for what, at, kop in [("Пост", text, m) for m in most] + ([] if only_text else [("Картинка", image, picture_most)]):
        say("%s: %s, %.0f и %.0f руб. за миллион токенов, расчет до %s" % (
            what, at.model, at.tokens_in * 1e6, at.tokens_out * 1e6, rub(kop)))
    if sum(most) + picture_most > MAX_KOP:
        say("Расчет выше предела %s Запросов не было." % rub(MAX_KOP))
        return False
    good = True
    for number, (job, kop) in enumerate(zip(jobs, most), 1):
        got = rewrite.run(key, job, partial(ai_gateway.chat, post=heard))
        good = result(say, "Пост", got.cost, kop, got.error) and good
        if got.tried:
            say("Пост: отклоненные ответы: %s" % ", ".join(got.tried))
        if got.invite:
            say("Пост: нейросеть вернула приглашение, о котором не просили")
        if got.body is not None:
            name = "post.txt" if number == 1 else "post-%d.txt" % number
            (out / name).write_text(got.body + "\n", encoding="utf-8")
    if only_text:
        return good
    ready, error, cost = pictures.run(key, pictures.Job(uuid.uuid4(), pictures.POST, image, prompt),
                                      partial(ai_gateway.picture, post=heard))
    if ready is not None:
        (out / "picture.jpg").write_bytes(ready)
    return result(say, "Картинка", cost, picture_most, error) and good


def result(say, what: str, cost: int, most: int, error: str | None) -> bool:
    say("%s: %s, %s" % (what, rub(cost), "отказ " + error if error else "годится"))
    if cost > most:  # предел токенов не соблюден: сервер занял бы под просьбу меньше, чем она стоит
        say("%s: дороже расчета, включать нельзя" % what)
    return error is None and cost <= most


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--only", choices=["text"])
    args = parser.parse_args()
    out = args.out
    key = os.environ.get("AI_KEY", "").strip()
    if not key:
        print("::error::не задан секрет router_ai_ru")
        return 1
    out.mkdir(parents=True, exist_ok=True)
    with (out / "report.md").open("w", encoding="utf-8") as report:
        def say(line: str) -> None:
            for file in (sys.stdout, report):
                print("- " + line, file=file, flush=True)
        return 0 if trial(key, out, say, only_text=args.only == "text") else 1


if __name__ == "__main__":
    sys.exit(main())
