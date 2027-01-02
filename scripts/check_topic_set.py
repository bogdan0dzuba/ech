#!/usr/bin/env python3
"""Проверка набора тем до загрузки в админку (Issue #516, решение 130; docs/CONTENT-GENERATION.md, раздел 2б).

Тред, который готовит набор тем, запускает скрипт на своем JSON и на распакованном входе (архив кнопки «Выгрузить вход
для набора тем»: content/<slug>/brief-public.md и site-pages.tsv):

    python3 -E -s <ech>/scripts/check_topic_set.py --set /tmp/topics/topics.json --input <каталог content/<slug>>

Ошибки (код выхода 1) это то, на чем сервер откажет при загрузке: формат проверяет та же функция, что
`POST /api/admin/clients/{id}/strategy-topics` (`app/echo_api/strategy.py::validate_topic_set`), brief_sha сверяется с
sha256 файла brief-public.md (сервер сверяет с текущим облачным брифом). Сверх сервера: набор треда только `source:
model`, и в запросе, активе и отрасли не должно быть похожего на ПДн (тема с ПДн не выгрузится в генерацию, модуль pii).
Замечания (код выхода 0) предсказывают решение правил сервера: дубль внутри набора, близкие темы, нет актива или он
короче 10 знаков, похожая своя страница или статья (заголовки статей из каталогов месяцев входа), нет списка страниц. Решает все равно сервер при сборке стратегии, а не скрипт.
Разбор чужих материалов (`research/` входа, docs/TOPIC-RESEARCH.md): запрос и актив не повторяют чужой заголовок, отметка
«Разбор ...» в reason сверяется с последним файлом. Сервер этого не проверяет: файл на него не доставляется.
Источник ценности (topic_value.py): asset начинается с источника, его слова в кавычках стоят в брифе. Сервер asset хранит как есть.
Темам, дословно взятым из прежнего набора того же клиента (query и asset из topics/ входа), отсутствие источника прощается:
так прежний набор переиздается без переписывания тем.
Выводы о прежних статьях и страницах (Issue #2067, `returns`): у набора треда поле pages заполнено хотя бы у одной темы
или стоит пустым списком (страниц о тех же услугах нет), иначе ошибка; группа прежнего набора без прежнего имени в новом
это замечание: сервер продолжит ее под похожим именем или выводы о ней пропадут. Страница, которую люди уже находят в
поиске (отметка сервера FOUND_MARK), а ни одна тема не называет, тоже замечание.
Подборка компаний своей отрасли («лучшие агентства», «топ-10 студий») темой не бывает (ranking, docs/CONTENT-QUALITY.md, раздел 8);
сервер этого не проверяет.

Сеть, база и модели не вызываются. Зависимость: snowballstemmer (scripts/requirements-articles.txt).
"""
import argparse
import datetime as dt
import hashlib
import json
import re
import sys
import urllib.parse
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
from echo_api import article_traits as at  # noqa: E402
from echo_api import pii, query_norm, topic_groups  # noqa: E402
from echo_api import strategy as st  # noqa: E402

import check_articles as ca  # noqa: E402
import check_research as cr  # noqa: E402
import topic_value as tv  # noqa: E402
import wordstat_keys as wk  # noqa: E402

SEGMENT_SHOWS = 10  # показов в месяц у запроса страницы отрасли: реже людей почти нет (порог предварительный)
ASSET_MIN = 10  # как generation_input.ASSET_MIN: короче выгрузка для генерации тему пропустит (тест сверяет)
MONTH_RE = re.compile(r"\d{4}-\d{2}")
SET_RE = re.compile(r"\d{4}-\d{2}-\d{2}")  # имя файла набора без расширения
FOUND_MARK = "# from_search="  # как app/echo_api/generation_input.FOUND_MARK (тест сверяет)
# Подборка компаний: клиент в ней сам участник, и первое место у него это реклама под видом обзора. Слова перечислены нарочно:
# «рейтинг компании», «вывести сайт в топ», «лучшая база компаний», «лучшие школьные рюкзаки» остаются темами, как и вопросы:
# «как выбрать лучшее агентство», «можно ли верить рейтингам».
_FIRMS = ("[а-я]*(?:компани|организаци|предприяти|фирм|агентств|студи|бюро|подрядчик|магазин|автосервис|клиник|стоматологи|"
          "салон|школ|застройщик|центр|туроператор|перевозчик|ресторан|кафе|отел|гостиниц|барбершоп|типографи|бригад|клуб)|"
          "мастерск(?:ая|ую|ой|ие|их)")
_PEOPLE = ("исполнител|специалист|мастер(?! класс)|юрист|адвокат|нотариус|врач|стоматолог|психолог|репетитор|преподавател|"
           "риелтор|риэлтор|дизайнер|архитектор|фотограф|косметолог")
_MAKERS = "[а-я]*(?:производител|изготовител|поставщик|бренд|сервис|платформ|завод|фабрик)"
_KIND = r"\d+|[a-z]+|веб|интернет|онлайн|сео|смм|ит|айти|диджитал|пиар|дизайн|бизнес|фитнес|"
_MANY = "(?:(?:" + _KIND + "[а-я]+[иы][ех]) ){0,3}"  # «лучших 10 московских seo агентств»
_ONE = "(?:(?:" + _KIND + "[а-я]+(?:ая|ую|ый|[нв]ое|[сц]к(?:ий|ое))) ){0,3}"  # «решение» и «предложение» не прилагательные
_FORM = "(?:[аеийоуыьюя]|[ео][вйм]|[ая](?:м|ми|х))?"
_QUESTION = re.compile(r"\b(?:как|какой|какую|почему|зачем|ли|чем|что)\b")
# «попасть в рейтинг лучших агентств», «сайт в топ 10»: место в чужом списке, а не свой список
_PLACE = re.compile(r"\b(?:в|во|из|на|до|к) (?:топ|рейтинг[а-я]{0,2})(?: \d+)?(?: лучших)?\b")


def _list_of(firms: str, people: str = "") -> re.Pattern:
    anyone = "(?:" + firms + ("|" + people if people else "") + ")"
    return re.compile(
        r"\b(?:(?:лучш|топов)[иы][ех] " + _MANY + anyone + _FORM +
        r"|(?:лучш|топов)(?:ая|[иы]й|[ео]е|ую|[ео]го|[ео]й) " + _ONE + anyone + _FORM +
        r"|(?:топ|top) " + _MANY + "(?:" + firms + ")" + _FORM +
        r"|(?:рейтинг[а-я]{0,2}|топ|top) " + _MANY + anyone + r"(?:й|ов|ей|(?<=[мвклоедц]))"  # «компаний», но не «компании»
        r")\b|^" + _MANY + anyone + r"[аиыя]?(?: [а-яa-z0-9]+){0,3} (?:(?:рейтинг|топ)\b(?! (?:в|на)\b)|лучшие$)")


RANKINGS = {"ranking": _list_of(_FIRMS, _PEOPLE), "ranking_makers": _list_of(_MAKERS)}

CODES = {
    "bad_body": "неверный формат набора: разрешены только поля source, generator, brief_sha, topics",
    "bad_source": "source должен быть model (набор треда) или manual",
    "bad_value": "неверное значение поля",
    "no_topics": "в наборе нет тем",
    "too_many": "тем больше %d" % st.MAX_TOPICS,
    "too_large": "набор больше %d КБ" % (st.MAX_BYTES // 1024),
    "bad_topic": "неверная тема: разрешены только cluster, query, intent, asset, reason, demand, pages, segment, service",
    "bad_intent": "намерение должно быть одним из: %s" % ", ".join(st.INTENTS),
    "required": "поле обязательно",
    "too_long": "поле длиннее допустимого",
    "bad_demand": "неверный спрос",
    "bad_pages": "pages это список до %d полных адресов страниц сайта (http или https, до %d знаков)" % (
        st.MAX_TOPIC_PAGES, st.MAX_PAGE_URL),
    "no_page_answer": "поля pages нет ни у одной темы, а на сайте есть свои страницы: назовите у тем страницы о той же "
                      "услуге (по ним сервер узнает, что уже приводит людей); таких страниц нет: поставьте \"pages\": []",
    "bad_segment": "segment: все слова отрасли должны быть в запросе вместе с услугой, одна тема на отрасль",
    "too_many_segments": "страниц под отрасли больше %d: оставить отрасли, которые ищут чаще" % st.MAX_SEGMENTS,
    "bad_service": "service: только у темы с намерением «покупка» и без segment, одна тема на услугу",
    "too_many_services": "страниц услуг больше %d: оставить главные услуги" % st.MAX_SERVICE_PAGES,
    "service_not_in_brief": "service: название услуги дословно из раздела брифа «Услуги и товары»",
    "no_segment_demand": "отрасль без доказанного спроса: такого запроса нет в снимке Вордстата или его ищут реже %d раз в "
                         "месяц (словоформа и порядок слов не важны)" % SEGMENT_SHOWS,
    "demand_from_model": "в наборе от модели спрос не пишется: число из снимка Вордстата ставит доставка",
    "not_model": "набор треда пишется с source: model (manual только для набора сотрудника, флаг --manual)",
    "brief_mismatch": "brief_sha не равен sha256 файла brief-public.md входа: набор сделан не по этому брифу",
    "no_brief": "во входе нет brief-public.md",
    "pii": "в запросе, активе, отрасли или услуге похоже на персональные данные",
    "bad_json": "файл не разбирается как JSON",
    "ranking": "подборка или рейтинг компаний, где клиент сам участник: возьмите «как выбрать» или сравнение способов "
               "(CONTENT-QUALITY.md, раздел 8)",
    "ranking_makers": "подборка производителей, брендов или сервисов: клиент сам один из них, значит возьмите «как выбрать» "
                      "(CONTENT-QUALITY.md, раздел 8)",
}


def ranking(text: str) -> str | None:
    """Код подборки компаний («лучшие агентства», «топ-10 веб-студий») или None. Слова в «» это цитата брифа, их не смотрим."""
    line = " ".join(re.findall(r"[а-я]+|[a-z]+|\d+", re.sub("«[^»]*»", " ", text).lower().replace("ё", "е")))
    line = "" if _QUESTION.search(line) else _PLACE.sub("|", line)
    return next((code for code, found in RANKINGS.items() if found.search(line)), None)


def read_pages(path: Path) -> list:
    """Свои страницы из site-pages.tsv: [(url, title, h1)]; строки-комментарии пропускаются. Нет файла: пусто."""
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        cols = (line.split("\t") + ["", ""])[:3]
        out.append(tuple(cols))
    return out


def read_found(path: Path) -> list:
    """Страницы, которые люди уже находят в поиске: отметки сервера в site-pages.tsv. Нет файла или отметок: пусто."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return [line.removeprefix(FOUND_MARK).strip() for line in lines if line.startswith(FOUND_MARK)]


def read_articles(cdir: Path) -> list:
    """Свои статьи клиента: [(путь, title)] из front matter файлов каталогов месяцев content/<slug>/<ГГГГ-ММ>/*.md
    (варианты каналов не берутся: у них тот же заголовок темы). Сервер сравнивает темы и с ними (strategy._own_pages)."""
    out = []
    if not cdir.is_dir():
        return out
    for month in sorted(d for d in cdir.iterdir() if d.is_dir() and MONTH_RE.fullmatch(d.name)):
        for f in sorted(month.glob("*.md")):
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
            if not lines or lines[0].strip() != "---":
                continue
            for line in lines[1:]:
                if line.strip() == "---":
                    break
                if line.startswith("title:"):
                    title = line[len("title:"):].strip().strip("\"'")
                    if title:
                        out.append(("%s/%s" % (month.name, f.name), title))
                    break
    return out


def _page(url: str) -> str:
    """Адрес для сравнения: без схемы, www, порта, %-кодов, якоря, параметров и косой черты на конце, имя сайта в punycode;
    номер записи WordPress («/?p=5») остается: это отдельная страница (почти как site_pages.page_key)."""
    address, _, query = url.split("://", 1)[-1].partition("#")[0].partition("?")
    host, slash, path = address.partition("/")
    number = "&".join(sorted(x for x in query.split("&") if re.fullmatch(r"(?:p|page_id)=[0-9]{1,12}", x)))
    return ca.ascii_host(host.partition(":")[0]).removeprefix("www.") + (slash + urllib.parse.unquote(path)).rstrip("/") + (
        "?" + number if number else "")


def _home(url: str) -> bool:
    return st.is_home(url) and "?" not in _page(url)


def _words(text: str) -> str:
    """Слова текста через пробел с краями: название услуги ищется в брифе целыми словами, знаки и регистр не важны."""
    return " %s " % " ".join(ca.tokens(text))


def check(body_bytes: bytes, brief: bytes | None, pages: list, manual: bool = False,
          articles: list = (), keys: list = (), former: list = ()) -> tuple[list, list, dict | None]:
    """(ошибки, замечания, чистый набор или None). Ошибка и замечание: (номер темы с 1 или None, поле или None, текст).
    keys: строки свежих снимков Вордстата: ими доказывается спрос на страницу отрасли. former: темы прежних наборов
    (former_sets): теме, чьи query и asset дословно взяты оттуда, источник в начале asset не обязателен (Issue #2146)."""
    if len(body_bytes) > st.MAX_BYTES * 2:  # как маршрут загрузки: тело больше 512 КБ не разбирается
        return [(None, None, CODES["too_large"])], [], None
    try:
        body = json.loads(body_bytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return [(None, None, CODES["bad_json"])], [], None
    try:
        clean = st.validate_topic_set(body)
    except st.TopicSetError as exc:
        n = exc.index + 1 if exc.index is not None else None
        return [(n, exc.field, CODES.get(exc.code, exc.code))], [], None
    errors, notes = [], []
    if clean["source"] != "model" and not manual:
        errors.append((None, "source", CODES["not_model"]))
    if brief is None:
        errors.append((None, "brief_sha", CODES["no_brief"]))
    elif clean["brief_sha"] != hashlib.sha256(brief).hexdigest():
        errors.append((None, "brief_sha", CODES["brief_mismatch"]))
    if not pages:  # strategy._decide: page_status none
        notes.append((None, None, "списка страниц сайта нет: сервер поставит каждой теме «нужна проверка»; сначала "
                                  "нужен запуск плана оптимизации и новый вход"))
    page_keys = []
    for url, title, h1 in pages:
        for text in (title, h1):
            stems = st.stemset(text)
            if stems:
                page_keys.append(("страницу " + url, stems, st.home_head(url, text)))
    for path, title in articles:
        stems = st.stemset(title)
        if stems:
            page_keys.append(("статью %s «%s»" % (path, title), stems, None))
    known, groups = {_page(url) for url, _, _ in pages}, {}
    for t in clean["topics"]:
        for url in t.get("pages", ()):
            groups.setdefault(_page(url), set()).add(st.topic_key(t["cluster"]))
    brief_ymyl = ca.ymyl_hits(ca.brief_section((brief or b"").decode("utf-8", "replace"), "Тематика", "Услуги и товары", "Компания"))
    offers = _words(ca.brief_section((brief or b"").decode("utf-8", "replace"), "Услуги и товары"))
    seen, kept = {}, []
    for i, t in enumerate(clean["topics"], 1):
        for value, name in ((t["query"], "query"), (t["asset"], "query"), (t.get("segment", ""), "segment"),
                            (t.get("service", ""), "service")):
            found = sorted(set(pii.kinds(value, names=False)))
            if found:
                errors.append((i, name, "%s (%s)" % (CODES["pii"], ", ".join(found))))
        for name in ("query", "asset"):
            found = ranking(t[name])
            if found:  # набор сотрудника решает человек: ему замечание
                (errors if found == "ranking" and not manual else notes).append((i, name, CODES[found]))
        if brief is not None and t.get("service") and _words(t["service"]) not in offers:
            errors.append((i, "service", CODES["service_not_in_brief"]))
        segment = st.segment_stems(t.get("segment"), t["query"])
        if segment:
            shows = t["demand"]["count"] if t["demand"] else wk.asked(t["query"], keys)
            if shows is None or shows < SEGMENT_SHOWS:
                errors.append((i, "segment", CODES["no_segment_demand"]))
            words = set(ca.word_stems(ca.tokens(t["query"])))
            for name, stems in ca._YMYL_STEMSET.items():
                if len(words & stems) >= 2 or (words & stems and name in brief_ymyl):
                    notes.append((i, "query", "слова раздела «%s»: статью с ymyl «нет» остановит проверка, возьмите "
                                              "другой запрос этой отрасли" % name))
        for url in t.get("pages", ()):
            if _home(url):
                notes.append((i, "pages", "главную страницу сервер не учтет: она не про одну услугу"))
            elif _page(url) not in known:
                notes.append((i, "pages", "страницы %s нет в site-pages.tsv: ее визиты, скорее всего, не учтутся" % url))
            elif len(groups[_page(url)]) > 1:
                notes.append((i, "pages", "страница %s названа у разных кластеров: сервер ее не учтет" % url))
        key, stems = st.topic_key(t["query"]), st.stemset(t["query"])
        if not key:
            notes.append((i, "query", "в запросе нет значимых слов: сервер поставит отказ"))
            continue
        if key in seen:
            notes.append((i, "query", "повторяет тему %d (словоформа, город или «цена»): сервер оставит одну" % seen[key]))
            continue
        seen[key] = i
        service = st.stemset(t.get("service"))  # страница услуги и статья о ней сервер близкими не считает
        near = next((n for n, s, o, page in kept if bool(service) == page and st.close_topics(stems, segment, s, o)), None)
        if near is not None:
            notes.append((i, "query", "близка к теме %d: сервер поставит «нужна проверка»" % near))
        kept.append((i, stems, segment, bool(service)))
        page = next((u for u, s, head in page_keys if st.covers(stems, segment, s, head=head)
                     or service and st.covers(service, segment, s, head=head)), None)
        if page is not None and service:
            notes.append((i, "service", "похожа на свою %s: если это страница услуги, сервер поставит «обновление» и новой "
                                        "страницы не будет" % page))
        elif page is not None:
            notes.append((i, "query", "похожа на свою %s: сервер поставит «обновление», «нужна проверка» "
                                      "или отказ, новой статьи не будет" % page))
        if not t["asset"]:
            notes.append((i, "asset", "нет своего актива (таблица, расчет, шаблон): сервер поставит отказ"))
        elif len(t["asset"]) < ASSET_MIN:
            notes.append((i, "asset", "актив короче %d знаков: выгрузка для генерации тему пропустит" % ASSET_MIN))
    if brief is not None and not manual:  # темы сотрудника решает человек; тему без актива отклонит сервер
        found = tv.problems([t["asset"] for t in clean["topics"]], brief.decode("utf-8", "replace"))
        old = {(t["query"], t.get("asset")) for topics in former for t in topics}
        given, spared = body["topics"], 0  # как в файле: прощается только дословное совпадение
        for i, why in found:
            if not clean["topics"][i]["asset"]:
                continue
            # только отсутствие источника: названный источник сверяется с брифом и у прежней темы
            if tv.split(clean["topics"][i]["asset"])[0] is None and (given[i]["query"], given[i].get("asset")) in old:
                spared += 1
                continue
            errors.append((i + 1, "asset", why))
        if spared:
            notes.append((None, "asset", "тем из прежних наборов без источника ценности: %d, оставлены как есть; новой теме "
                                         "и теме с другим query или asset источник обязателен" % spared))
    return errors, notes, clean


def former_sets(cdir: Path, body_bytes: bytes, today: str | None = None) -> list:
    """Темы прежних наборов, новые первыми: файлы topics/<ГГГГ-ММ-ДД>.json входа до сегодняшнего дня (сегодняшний это сам
    проверяемый набор или его черновик), кроме самого проверяемого. Испорченная тема не берется."""
    today, sets = today or dt.datetime.now(dt.UTC).date().isoformat(), []
    for f in sorted((cdir / "topics").glob("*.json"), reverse=True):
        if not SET_RE.fullmatch(f.stem) or f.stem >= today:
            continue
        raw = f.read_bytes()
        if raw == body_bytes:
            continue
        try:
            topics = [t for t in json.loads(raw)["topics"]
                      if isinstance(t["cluster"], str) and isinstance(t["query"], str)
                      and isinstance(t.get("asset"), str | None)]
        except (ValueError, KeyError, TypeError):
            continue
        if topics:
            sets.append(topics)
    return sets


def leaning(works: dict, topics: list, previous: list) -> list:
    """Замечания: каких тем по вышедшим статьям клиента (article_traits) должно стать больше или меньше, а не стало. Половины
    набора хватает, больше признак занимать не обязан, а намерения (и источники) из «чаще» делят ее на всех: у темы одно
    намерение. Страниц отраслей больше MAX_SEGMENTS и общих тем больше GENERAL_MAX набор не вмещает. Признаки заголовка
    смотрим по запросу темы: с него заголовок начинается."""
    def share(rows: list, key: str) -> float | None:
        """Доля тем с признаком среди тех, у кого он известен: у давних наборов источника ценности нет."""
        known = [has for t in rows if (has := at.of(t["query"], t.get("intent"), t.get("asset"), t.get("segment"))[key]) is not None]
        return sum(known) / len(known) if known else None

    def full(key: str) -> bool:
        rivals = next((g for g in (at.INTENTS.values(), at.SOURCES.values()) if key in g), (key,))
        most = {"industry": st.MAX_SEGMENTS, "general": tv.GENERAL_MAX}.get(key, len(topics))
        return (sum(share(topics, k) or 0 for k in works.get(at.MORE, ()) if k in rivals) >= 0.5
                or sum(at.of(t["query"], asset=t.get("asset"), segment=t.get("segment"))[key] or 0 for t in topics) >= most)

    notes = []
    for word, keys in works.items():
        for key in keys:
            new, old = share(topics, key) or 0.0, share(previous, key)
            if (new and full(key) or new > (old or 0)) if word == at.MORE else (not new or old is None or new < old):
                continue
            notes.append((None, "topics", "у этого клиента люди из поиска %s находят статьи, где есть %s, а таких тем в наборе "
                                          "%d%%%s: возьмите их %s или напишите в описании PR, почему нельзя" % (
                                              at.WORDS[word], at.TRAITS[key].author, round(100 * new),
                                              "" if old is None else ", в прежнем %d%%" % round(100 * old),
                                              "больше" if word == at.MORE else "меньше")))
    return notes


def returns(body_bytes: bytes, clean: dict, pages: list, former: list, found: list = ()) -> tuple[list, list]:
    """(ошибки, замечания): дойдут ли до нового набора выводы о прежних страницах и статьях. former: имена групп прежних
    наборов, новые первыми; говорим о последнем, а пару ищет то же правило, что на сервере (topic_groups), и ему нужны
    все: стояли рядом когда угодно, значит, группы разные. found: страницы из read_found."""
    errors, notes = [], []
    if any(not _home(url) for url, _, _ in pages) and not any(
            isinstance(t.get("pages"), list) for t in json.loads(body_bytes)["topics"]):
        errors.append((None, "pages", CODES["no_page_answer"]))
    linked = {_page(url) for t in clean["topics"] for url in t.get("pages", ())}
    loose = [url for url in found if _page(url) not in linked]
    if loose:
        notes.append((None, "pages", "люди уже находят в поиске, а ни одна тема не называет: %s. Страницу об услуге брифа "
                                     "назовите у тем этой услуги, об остальных (контакты, вакансии) напишите в описании "
                                     "PR, почему не подошли" % ", ".join(loose)))
    names = {st.topic_key(t["cluster"]) for t in clean["topics"]}
    groups = topic_groups.Groups((t["cluster"] for t in clean["topics"]), former)
    for name in former[0] if former else ():
        if st.topic_key(name) in names or not st.topic_key(name):  # без значимых слов выводов о группе не бывает
            continue
        found = groups.matches(name)
        what = ("сервер сочтет ее продолжением «%s»" % found[0] if len(found) == 1 else
                "подходит сразу к нескольким (%s), выводы о ее статьях пропадут" % ", ".join("«%s»" % n for n in found)
                if found else "в новом наборе не нашлась, выводы о ее статьях пропадут")
        notes.append((None, "cluster", "группа прежнего набора «%s»: %s. Группу о той же услуге назовите прежним именем, "
                                       "о другой услуге так, чтобы имена не вкладывались" % (name, what)))
    return errors, notes


def no_services(clean: dict, brief: bytes | None) -> list:
    """Замечание набору треда: ни одной страницы услуги (docs/STRATEGY.md, раздел 5б)."""
    offers = ca.brief_section((brief or b"").decode("utf-8", "replace"), "Услуги и товары")
    if not offers.strip() or any(t.get("service") for t in clean["topics"]):
        return []
    return [(None, "service", "в наборе нет ни одной страницы услуги: добавьте темы с полем service для услуг брифа без своей "
                              "страницы в site-pages.tsv; у всех услуг страницы уже есть: напишите это в описании PR")]


def _line(kind: str, item) -> str:
    n, field, text = item
    where = ", ".join(x for x in ("тема %d" % n if n else "", "поле %s" % field if field else "") if x)
    return "%s: %s%s" % (kind, text, " (%s)" % where if where else "")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Проверка набора тем до загрузки (docs/CONTENT-GENERATION.md, раздел 2б)")
    ap.add_argument("--set", required=True, type=Path, help="JSON набора тем (docs/STRATEGY.md, раздел 4)")
    ap.add_argument("--input", required=True, type=Path, help="каталог content/<slug> из архива входа")
    ap.add_argument("--manual", action="store_true", help="разрешить source: manual (набор сотрудника)")
    args = ap.parse_args(argv)
    brief_path = args.input / "brief-public.md"
    brief = brief_path.read_bytes() if brief_path.is_file() else None
    raw, pages = args.set.read_bytes(), read_pages(args.input / "site-pages.tsv")
    former = [] if args.manual else former_sets(args.input, raw)
    errors, notes, clean = check(raw, brief, pages, args.manual, read_articles(args.input), wk.client_rows(args.input)[1],
                                 former)
    if clean is not None and not args.manual:
        listed = args.input / "site-pages.tsv"
        names = [list(dict.fromkeys(t["cluster"] for t in topics)) for topics in former]
        more = returns(raw, clean, pages, names, read_found(listed))
        works = at.read(listed.read_text(encoding="utf-8") if listed.is_file() else "")
        errors, notes = errors + more[0], notes + more[1] + no_services(clean, brief)
        notes += leaning(works, clean["topics"], former[0] if former else [])
    if clean is not None:
        keys = wk.client_rows(args.input)[1]
        more = cr.check_topics(args.input, clean["topics"], asked=lambda q: wk.asked(q, keys) is not None)
        errors, notes = errors + more[0], notes + more[1]
    for e in errors:
        print(_line("ошибка", e))
    for n in notes:
        print(_line("замечание", n))
    if clean is not None:
        found = wk.demands(args.input, [t["query"] for t in clean["topics"]])
        if wk.client_rows(args.input)[1]:  # числа в карточки поставит доставка, здесь только сколько тем их получит
            print("тем, чей запрос есть в снимке Вордстата: %d из %d (им доставка поставит число, если клиент в wordstat-clients.txt)" % (sum(d is not None for d in found), len(found)))
        clusters = sorted({t["cluster"] for t in clean["topics"]})
        intents = {k: sum(1 for t in clean["topics"] if t["intent"] == k) for k in st.INTENTS}
        print("тем: %d, из них страниц под отрасль: %d, страниц услуг: %d, кластеров: %d, намерения: %s" % (
            len(clean["topics"]), sum("segment" in t for t in clean["topics"]), sum("service" in t for t in clean["topics"]), len(clusters),
                                                       ", ".join("%s %d" % kv for kv in intents.items() if kv[1])))
        print("источник ценности: %s" % ", ".join("%s %d" % (k.lower(), n) for k, n in tv.counts([t["asset"] for t in clean["topics"]]).items()))
    print("итог: %s" % ("ошибки, набор не загружать" if errors else "можно загружать"))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
