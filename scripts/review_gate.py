#!/usr/bin/env python3
"""Ворота приемки (Issue #729, решение 165, docs/REVIEW-TIERS.md раздел 8).

Читает комментарии PR в строгом формате вердикта (docs/COORDINATION.md §3) и ставит на head SHA PR статус коммита
«Приемка» (commit status, решение 853; до него был check run): зеленый, когда на этом SHA набраны вердикты по уровню
приемки. Ничего не сливает и не читает код PR: только API GitHub (комментарии, список файлов, коммиты). Запускается из .github/workflows/review-gate.yml
по событиям workflow_run (CI PR завершен) и issue_comment, определение workflow берется из main, не из PR.

Что это и чем не является. Ворота проверяют форму вердиктов (правило У6 и форму переноса по У4): на текущем head есть
вердикты нужных ролей от разных сессий, сессии не из сессий автора, нет более нового отрицательного вердикта, уровень
не ниже границы по путям файлов, у PR с миграцией main не изменил app/migrations после ответвления. Вердикты прежнего
head действуют на новом, если само изменение PR не поменялось (влит только main) или одна сессия приняла дельту вне ядра
(строка `дельта=`), см. Gate.same_heads и Gate.delta_error. Готовность к
приемке (У1), номера (У2) и свежесть ветки (У7) остаются за людьми. Ворота не доказывают независимость: все
комментарии пишет одна учетная запись, как и раньше; они убирают случайные ошибки (вердикт на старом SHA, одна роль из
двух), а не злонамеренного участника.

Запуск: python3 -I scripts/review_gate.py (окружение Actions: GITHUB_TOKEN, GITHUB_REPOSITORY, GITHUB_EVENT_NAME,
GITHUB_EVENT_PATH, GITHUB_RUN_ID, GITHUB_SERVER_URL; для ручного запуска вход pr в INPUT_PR).
Код 0: расчет выполнен (результат в статусе «Приемка», красный статус это тоже успешный расчет), 1: сбой расчета.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass, field

CHECK_NAME = "Приемка"  # контекст статуса коммита; это имя обязательно в ruleset main (источник ACTIONS_APP_ID)
FAILED = "сбой расчета ворот"  # начало описания статуса при любом сбое (evaluate_pr, missed)
BEGIN = "пересчет: расчет начат"  # описание статуса pending в начале расчета (Reporter)
RACE = "гонка расчетов: итог устарел, нужен пересчет (запуск «Ворота приемки» с номером PR)"  # Reporter.finish
STATUS_DESCRIPTION_MAX = 140  # предел описания статуса коммита в API GitHub
ACTIONS_APP_ID = 15368  # приложение GitHub Actions: так записан источник обязательных проверок в ruleset main
# Кто может писать вердикты. До отдельной учетной записи агентов (docs/DEPLOY-SECURITY.md, раздел Б) это владелец
# репозитория, под ним работают и агенты. Комментарий чужого пользователя публичного репозитория не засчитывается.
TRUSTED_LOGINS = frozenset({"bogdan0dzuba"})
TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
# Комментарии агентов приходят от имени пользователя через приложение GitHub «Claude» (user-to-server); отметка
# performed_via_github_app у них slug=claude (проверено на PR 685). Комментарий другого приложения не засчитывается.
CODEX_APP_SLUG = "chatgpt-codex-connector"  # Codex: вердикт годится как одна из ролей и только на PR Claude (Gate.codex_ok)
TRUSTED_APP_SLUGS = frozenset({"claude", CODEX_APP_SLUG})
CLAUDE_BRANCH = "claude/"
ROLES = ("сломай", "документы")
CARRY_ROLE = "координатор"  # перенос вердиктов на head, где изменился только номер решения (У4, раздел 8)
BOTH = "обе"  # составная роль «документы»+«сломай» легкого и среднего уровней (REVIEW-TIERS §1, §1а)
LEVELS = ("легкий", "средний", "полный")
RANK = {name: i for i, name in enumerate(LEVELS)}
APPROVED, CHANGES, INCOMPLETE = "APPROVED", "CHANGES REQUESTED", "INCOMPLETE"
# Метки, по которым GitHub не запускает workflow по push (#801): попав в заголовок или текст squash-коммита, они оставили бы
# main без CI, пересчета ворот и «Выката». skip-checks берется с начала любой строки, а не только из хвоста сообщения:
# при squash сообщения коммитов склеиваются, и строка может оказаться хвостом.
SKIP_CI = re.compile(r"\[(?:skip ci|ci skip|no ci|skip actions|actions skip)\]|^skip-checks:[ \t]*true\b", re.IGNORECASE | re.MULTILINE)
MAX_CARRY_DEPTH = 4
MAX_CARRY_FILES = 100
MAX_SAME_HEADS = 5  # прежних head, чье изменение сверяется с текущим (по три запроса к API на каждый)
MAX_PAGES = 30
LIMIT_WAIT = 60  # секунд ожидания на весь расчет, когда GitHub ограничил запросы (задание живет 5 минут)
SWEEP_WINDOW = 90 * 60  # сколько секунд после сорванного расчета ворота ищут пропущенные PR (missed); запас обновляется раз в час
STUCK = 10 * 60  # расчет, начатый раньше, уже не идет

SHA = r"[0-9a-fA-F]{40}"
HEADER = re.compile(
    r"^Проверка(?: (\d+) из (\d+))? \| head (" + SHA + r")(?: \| уровень: (легкий|облегченный|средний|полный))?"
    r" \| роль: «(сломай|документы|документы и решения|координатор)»(?:\+«(сломай|документы)»)?"
    r" \| вердикт: (APPROVED|CHANGES REQUESTED|INCOMPLETE)[ \t]*$"
)
SESSION_LINE = re.compile(r"^session=(session_[0-9A-Za-z]{8,})(?![0-9A-Za-z])", re.IGNORECASE)
# Codex пишет номер сессии по-своему: `session=codex-break-1213-...`, `session=session_codex_...`, `batch=... session=<uuid>`
CODEX_SESSION_LINE = re.compile(r"^(?:batch=\S+[ \t]+)?session=([0-9A-Za-z][0-9A-Za-z_\-]{7,})[ \t]*$", re.IGNORECASE)
DELTA_LINE = re.compile(r"^дельта=(" + SHA + r")[ \t]*$")
CARRY_LINE = re.compile(r"^перенос=(" + SHA + r")[ \t]*$")
NUMBER_LINE = re.compile(r"^номер=(\d{3})->(\d{3})[ \t]*$")
SESSION_URL = re.compile(r"claude\.ai/code/(session_[0-9A-Za-z]{8,})", re.IGNORECASE)

# Путь -> нижняя граница уровня (REVIEW-TIERS разделы 1, 1а, 2 и У3). Граница только повышает уровень и в одну сторону
# строже правил: легкий уровень только у документов и `web/src` вне чувствительных мест, средний только у `app/echo_api`
# из явного списка служебных модулей и их тестов, все остальное и любой неизвестный путь полный. Пути не знают содержания:
# чувствительный экран по имени, функцию, чей результат уходит наружу, и ослабление теста уровень по пути не определит,
# это по-прежнему проверяют приемщик и поле «Уровень приемки».
FULL_FILES = frozenset({
    "AGENTS.md", "CLAUDE.md", "REVIEW.md", "docs/COORDINATOR.md", "docs/COORDINATION.md", "docs/REVIEW-TIERS.md",
    "docs/DEPLOY-SECURITY.md", "app/pyproject.toml", "app/requirements.in", "app/requirements.lock",
    "web/src/test-setup.ts",
    # документы о доступах, ключах, входе, удалении и копиях (REVIEW-TIERS §1 п. 3 и раздел 2)
    "docs/oauth-google.md", "docs/oauth-yandex.md", "docs/set-secret.md", "docs/google-verification.md",
    "docs/server-setup.md", "docs/SYSUPDATE.md", "docs/BACKUP.md", "docs/DATA-DELETION.md", "docs/TILDA-LOGIN.md",
    "docs/EMAIL.md",
})
FULL_PREFIXES = (".github/", "ops/", "scripts/", "app/migrations/", "docs/security/", "deploy-gate/",
                 "web/src/admin/", "web/src/api/", "web/src/auth/", "web/src/guides/")
FULL_BASENAMES = frozenset({"conftest.py", "package.json", "package-lock.json", "requirements.txt"})
# чувствительные файлы web/src (REVIEW-TIERS §1 п. 2); совпадение по имени до первой точки, тесты тех же файлов тоже
ROOT_SENSITIVE = frozenset({"app", "layout", "roles", "setup", "config", "connections", "google", "errors",
                            "loadprobe",  # проба сайта клиента: внешний запрос с сервера
                            "startpage",  # что открыть сотруднику при входе: список экранов по правам (Issue #1671)
                            "pageedit", "pagemerge", "oldposts"})  # тексты согласия на правку и объединение вышедших страниц, на старые записи WordPress
SCREEN_SENSITIVE = frozenset({
    "accessinvite",  # создание и отзыв ссылки на подключение одного сайта (решение 1241)
    "layout", "googleaccess", "wordpressaccess", "wordpresssection", "webmasterverify", "publishingcard", "manualpublishing", "published", "siteedit",
    "login", "settings", "notify", "projectswitcher", "strategy", "articles", "articleview", "articlecard", "cardview", "readerslot",
    "packagecard", "packagetext", "blogcard", "quicksite", "leadgoals", "siteplan", "firstdiagnostics", "audit",
    # экраны с изменяющими методами api (REVIEW-TIERS §1 п. 2): токен и согласие на автослияние, место блога (#801, С2), выбор репозитория приложения GitHub (решение 819), экран «Подключение блога» (docs/CONNECT-BLOG.md), отключение сайта владельцем (решение 917).
    # Полноту списка сверяет тест test_screens_with_mutating_api_are_full по той же логике, что команда §1.
    "repoaccess", "blogplace", "githubappconnect", "blogconnect", "siteoff",
    "helpask",  # обращение клиента к нам письмом (Issue #560)
    # Telegram-канал клиента: код владения, согласие на публикации и отключение (Refs #817, #1127).
    "telegramaccess",
    # Добавление сайта клиента в Google: подтверждение аккаунта и код подтверждения (Issue #357).
    "googlesitecard",
    # Проверка страниц в поиске: согласие хранить числа Google, запрет новых статей, решения по страницам (решение 1344).
    "pagewatch",
    # итог по страницам: отзыв разрешений и снятие паузы выпуска владельцем (решение 1400)
    "pagesoutcome",
    # Разрешения клиента, чей сайт ведет сотрудник: выключение правки страниц (решение 1688).
    "seatpermissions",
    # Правка вышедших страниц: разрешение и согласие на запись в репозиторий сайта (Issue #1359);
    # "pagelink": выбор места и предложение внутренней ссылки; "pagelinkbatch": подбор и одно согласие на список.
    # "pageeditconsent": само разрешение владельца.
    "pageedit", "pagelink", "pagelinkbatch", "pageeditconsent", "pagemerge",
    # старые записи WordPress: разрешение владельца; карточка правки с кнопками согласия и возврата (Issue #1590)
    "oldpostsconsent", "siteeditcard",
    # отказ от анонса статьи до отправки (решение 1288)
    "announcements", "postcall", "draftedit", "postpicture", "signatures", "pictureprompt",
    # сообщество ВКонтакте клиента: ключ сообщества, согласие на публикации и отключение (решение 1286)
    "vkaccess", "threadsaccess",
    # канал клиента в Дзене: адрес со слов владельца (Issue #1131)
    "dzenaccess",
    "dzensteps",  # метатег на сайт клиента и ответы Дзена о ленте (Issue #1928)
    "dzenrepo",  # разрешение держать ленту файлом в репозитории сайта (Issue #1938)
    # план месяца: комментарий к теме и замена темы из резерва (приоритет 3 владельца 18.12.2026)
    "planmonth",
    # способы входа (пароль, отвязка) и сеансы в настройках (решение 900)
    "loginmethodscard", "sessionscard", "startpage",
    # вопрос о письмах на «Обзоре»: согласие клиента (Issue #626)
    "mailquestion",
    # «О компании» с автозаполнением: подтверждение пишет анкету, автосохранение черновика (решение 935, пакет П3)
    "companyprofile", "usecompanydraft",
    # смена аккаунта в браузере (docs/ACCOUNT-SWITCH.md): переключение и выход из всех аккаунтов
    "accountswitcher",
    # переименование проекта владельцем в настройках (решение 107, PATCH /api/projects/{id})
    "projectname",
    # настройка сайта под ключ: согласие на запись в аккаунт и на сайт, запуск, отмена (Issue #1207)
    "sitesetupcard",
    # Общий доступ команды и чтение статей выбранного сайта (решение 1240).
    "teamsettings", "mysites", "siteconnections",
    # отправка недельного отчета в чат клиента из списка сайтов (решение 1323)
    "sitereport",
    # согласование всех ждущих статей разом (решение 1329)
    "approveall",
    # логика чувствительных экранов: имя с Model, чтобы не совпадало с файлом экрана на дисках Mac и Windows
    "notifymodel", "planmonthmodel", "siteeditmodel", "siteplanmodel", "strategymodel",
})
SCREEN_PREFIXES = ("connect", "deletion", "brief")
# Средний уровень по пути в app/echo_api только у явного списка модулей (и их тестов app/tests/test_<модуль>*.py).
# Список сейчас пуст: ни один модуль не прошел проверку условий §1а (результат не выходит наружу, нет данных клиента,
# секретов, внешних вызовов и правил проверок), поэтому весь app/echo_api и app/tests по воротам полный. Модуль вносит
# в список только PR полного уровня, где приемка подтвердила условия §1а для этого модуля.
MEDIUM_APP_MODULES: frozenset = frozenset()
LIGHT_ROOT_MD = re.compile(r"^[^/]+\.md$")
# Легкий уровень по СОДЕРЖАНИЮ для статических ресурсов (решение 1199, REVIEW-TIERS §1б). Путь `site/` и `web/public/`
# остается полным, но файл получает легкий уровень, если он только растровая картинка или шрифт в каталоге ресурсов,
# либо единственное изменение в нем это подъем номера версии ссылки на ресурс `/имя.ext?v=N` (сброс кеша), строка в
# строку на своем месте. SVG и все исполняемое (js, css, html, mjs) картинкой не считаются: svg может нести скрипт.
# Переименование, удаление, симлинк и текст под видом картинки легкими не бывают: картинка это двоичный файл обычного
# режима (в записи API нет patch, по дереву head это `file`, а не `symlink`), сборка Vite идет по симлинку и кладет
# содержимое цели в релиз.
ASSET_DIRS = ("site/assets/", "site/static/", "site/client-assets/", "web/public/")
ASSET_EXT = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".ico", ".woff2"})
VERSION_DIRS = ("site/", "web/public/")
# ссылка на ресурс своего сайта: кавычка или скобка, затем путь от корня или имя без схемы и хоста, расширение ресурса,
# `?v=` и число, после которого сразу конец ссылки. Версия API (`https://x/rates.json?v=1`), тернарник и константы кода не подходят.
ASSET_VERSION = re.compile(
    r"(['\"(])(/?[A-Za-z0-9_\-][A-Za-z0-9_\-./]*\.(?:png|jpe?g|webp|gif|ico|svg|css|js|mjs|webmanifest|woff2?)\?v=)"
    r"(\d{1,6})(?=['\"&#)\s>]|$)")
MAX_VERSION_LINES = 20
# Текстовая страница сайта `site/pages/<slug>.md` (REVIEW-TIERS §1в) это данные со строгим разбором (site/lib/text-pages.mjs:
# без HTML и картинок), их проверяет обязательный CI (ci.yml, site-pages): легкий уровень, одна приемка. Удаление и
# переименование страницы ломают ссылки на нее и остаются полными.
TEXT_PAGE = re.compile(r"^site/pages/[a-z0-9]+(?:-[a-z0-9]+)*\.md$")
MAX_REGULAR_CHECKS = 30  # проверок режима файла (запросов к API) на один PR; больше файлов: полный уровень
# Только русский текст на экране вне ядра (решение владельца 22.12.2026, REVIEW-TIERS §1г): эти чувствительные экраны по
# пути остаются полными, но правка одних слов получает легкий уровень. Экраны денег, доступов, данных клиентов, записи на
# сайты и сообщений людям сюда не входят, как и согласование плана и статей (Strategy, PlanMonth, Articles) и общий доступ
# команды (MySites); сомнение решается в пользу двух приемок.
TEXT_SCREENS = ("SitePlan", "FirstDiagnostics", "ProjectName")
TEXT_SCREEN = re.compile(r"^web/src/screens/(?:%s)\.tsx$" % "|".join(TEXT_SCREENS))
RU_TEXT = re.compile(r"[А-Яа-яЁё]+(?:[ \u00a0,.:;!?«»—–\-]+[А-Яа-яЁё]+)*[.!?…]*")
CORE_LINE = re.compile(
    r"===|!==|==|!=|\bcase\b|includes\(|indexOf\(|\.has\(|startsWith|endsWith|\.match\(|RegExp"  # русская строка в логике
    r"|[{,]\s*[\"'][^\"']*[\"']\s*:"  # ключ объекта
    r"|публик|выход|выйд|выйт|вышл|вышед|выпуск|утвер|решени|реша|меня|измен|исправ|запис|снят|снима"  # запись на сайт
    r"|цен|деньг|денег|спис|стоим|стоит|плат|счет|покуп"  # деньги
    r"|соглас|оплат|руб|₽|ндс|тариф|удал|отозв|отзыв|отзов|парол|ключ|токен|доступ|персональн|оферт|возврат|договор|письм"
    r"|отправ|telegram|разреш|подтвер", re.IGNORECASE)
MAX_TEXT_LINES = 60
# Правка обычного теста в дельте (У9, test_only_change): тест не попадает на сервер и в кабинет, риск у него один, ослабить
# проверку. Поэтому прежние проверки и объявления тестов должны остаться нетронутыми строка в строку, а тесты тем раздела 2
# REVIEW-TIERS (вход, деньги, данные клиентов, миграции, публикация и другие, по имени файла) в дельте смотрят обе роли.
TEST_FILE = re.compile(r"^(?:app/tests/test_[A-Za-z0-9_]+\.py|web/src/(?:[A-Za-z0-9_\-]+/)*[A-Za-z0-9_\-]+\.test\.tsx?)$")
FULL_TEST = re.compile(
    r"whitelist|allowlist|isolation|attack|access|guard|gate|scope|roles?(?![a-z])|switch|auth|login|logout|passw|session|totp|mfa"
    r"|csrf|token|secret|crypt|rewrap|cred|key|invite|team|account|admin|support|pay|billing|financ|ledger|tariff|commerce|packag"
    r"|profit|sales|proposal|activation|budget|cost|limit|delet|erase|retention|consent|contact|lead|pii|personal|client|brief"
    r"|compan|project|migrat|model|database|config|backup|restore|hold|publi|wordpress|wp_|tilda|telegram|tg_|threads|vk|social"
    r"|crosspost|site_edit|siteedit|page_?edit|page_?file|site_off|siteoff|blog|repo|github|mail|notify|alert|google|yandex|webmaster|metrika|connect"
    r"|content|import|article|generat|author|settings|audit|manual|probe|fetch|gateway|indexnow", re.IGNORECASE)
TEST_ASSERT = re.compile(r"\bassert|\bexpect\b|\braises\b|\btoThrow\b")
TEST_CASE = re.compile(r"\bdef test|\bclass Test|\b(?:it|test|describe)\b[\w.]*\s*\(")
TEST_WEAKENING = re.compile(
    r"\bskip(?:if|_module)?\b|\bskipIf\b|\brunIf\b|\bxfail\b|\bimportorskip\b|\.only\b|\.todo\b|\.fails\b|\bx(?:it|describe)\b"
    r"|\b__test__\b|\bcollect_ignore\b|\bpytestmark\b|\beslint-disable|@ts-(?:ignore|nocheck|expect-error)", re.IGNORECASE)

def path_floor(path: str) -> str:
    """Нижняя граница уровня для одного пути."""
    if not path or path.startswith("/") or ".." in path.split("/"):
        return "полный"
    base = path.rsplit("/", 1)[-1]
    if path in FULL_FILES or base in FULL_BASENAMES or path.startswith(FULL_PREFIXES):
        return "полный"
    if path.startswith("docs/") or LIGHT_ROOT_MD.match(path):
        return "легкий"
    if path.startswith("web/src/"):
        rel = path[len("web/src/"):]
        stem = base.split(".", 1)[0].lower()
        if "/" not in rel and stem in ROOT_SENSITIVE:
            return "полный"
        if rel.startswith("screens/") and (stem in SCREEN_SENSITIVE or stem.startswith(SCREEN_PREFIXES)):
            return "полный"
        return "легкий"
    stem = base[:-3] if base.endswith(".py") else base
    if path.startswith("app/echo_api/") and path.count("/") == 2 and base.endswith(".py") and stem in MEDIUM_APP_MODULES:
        return "средний"
    if path.startswith("app/tests/") and path.count("/") == 2 and base.endswith(".py") and any(
            stem == "test_" + m or stem.startswith("test_" + m + "_") for m in MEDIUM_APP_MODULES):
        return "средний"  # тесты тех же модулей
    return "полный"


def floor_level(paths: list[str], light: frozenset | set = frozenset()) -> str:
    """Нижняя граница по всем файлам PR; пустой список (список файлов не получен) это полный. light: пути, которые по
    содержанию изменения признаны статическими ресурсами (static_asset_change), текстовыми страницами сайта
    (text_page_change) или правкой только текста экрана (screen_text_change) и получают легкий уровень."""
    if not paths:
        return "полный"
    return max(("легкий" if p in light else path_floor(p) for p in paths), key=RANK.__getitem__)


def _split_versions(line: str) -> tuple[list[str], list[int]] | None:
    """Строка без чисел версий (куски между ними) и сами числа; None, если ссылок на ресурс с `?v=N` в строке нет."""
    parts, nums, pos = [], [], 0
    for m in ASSET_VERSION.finditer(line):
        parts.append(line[pos:m.start(3)])
        nums.append(int(m.group(3)))
        pos = m.end(3)
    if not nums:
        return None
    parts.append(line[pos:])
    return parts, nums


def _line_pairs(patch: str) -> list[tuple[str, str]] | None:
    """Пары «было, стало» из patch, разобранного по ханкам: изменение это блок из k строк `-`, сразу за ним k строк `+`,
    строки блока сопоставляются по порядку; между блоками только контекст. Строка без пары (добавление, удаление,
    перенос в другое место) и пометка «нет перевода строки» дают None."""
    pairs: list[tuple[str, str]] = []
    minus: list[str] = []
    plus: list[str] = []
    state = "ctx"  # ctx: вне блока, minus: идут `-`, plus: идут `+`
    for line in patch.split("\n") + [""]:  # пустая строка в конце закрывает последний блок
        if line.startswith("\\"):
            return None
        if line.startswith("-"):
            if state == "plus":
                return None  # `+` и сразу `-`: не блок «было, стало»
            state = "minus"
            minus.append(line[1:])
        elif line.startswith("+"):
            state = "plus"
            plus.append(line[1:])
        else:  # контекст или заголовок ханка закрывает блок
            if len(minus) != len(plus):
                return None
            pairs += zip(minus, plus)
            minus, plus, state = [], [], "ctx"
    return pairs


def version_bump_only(patch: str) -> bool:
    """True, если в patch файла изменены только номера версии ссылки на ресурс `/имя.ext?v=N` (N растет), а остальное в
    строках то же и стоит на том же месте (_line_pairs). Больше MAX_VERSION_LINES строк и patch без изменений: False."""
    pairs = _line_pairs(patch)
    if not pairs or len(pairs) > MAX_VERSION_LINES:
        return False
    for was, now in pairs:
        a, b = _split_versions(was), _split_versions(now)
        if not a or not b or a[0] != b[0] or len(a[1]) != len(b[1]):
            return False
        if any(y < x for x, y in zip(a[1], b[1])) or not any(y > x for x, y in zip(a[1], b[1])):
            return False
    return True


def screen_text_change(f: dict) -> bool:
    """Один файл PR (запись API pulls/files) это правка только русского текста на экране вне ядра (REVIEW-TIERS §1г):
    файл из TEXT_SCREENS изменен, в каждой паре строк «было, стало» отличается только русский текст, в паре нет
    сравнения строк и слов ядра (CORE_LINE). Цифры, разметка и код входят в остаток и должны совпасть."""
    patch = f.get("patch")
    if f.get("status") != "modified" or f.get("previous_filename") or not isinstance(patch, str):
        return False
    if not TEXT_SCREEN.fullmatch(f.get("filename") or ""):
        return False
    pairs = _line_pairs(patch)
    if not pairs or len(pairs) > MAX_TEXT_LINES:
        return False
    return all(RU_TEXT.sub("Т", was) == RU_TEXT.sub("Т", now) and not CORE_LINE.search(was)
               and not CORE_LINE.search(now) for was, now in pairs)


def static_asset_change(f: dict) -> bool:
    """Один файл PR (запись API pulls/files) по именам, статусу и patch это изменение только статического ресурса:
    двоичная растровая картинка или шрифт в каталоге ресурсов (добавлена или заменена) либо подъем версии `?v=N` в файле
    под site/ или web/public/. Режим файла (не симлинк) проверяет вызывающий, см. Gate.regular_file."""
    name = f.get("filename") or ""
    if not name or f.get("previous_filename") or name.startswith("/") or ".." in name.split("/"):
        return False
    status = f.get("status")
    ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name.rsplit("/", 1)[-1] else ""
    if status in ("added", "modified") and name.startswith(ASSET_DIRS) and ext in ASSET_EXT:
        return not f.get("patch")  # двоичный файл patch не получает; текст и симлинк под видом картинки получают
    return (status == "modified" and name.startswith(VERSION_DIRS) and isinstance(f.get("patch"), str)
            and version_bump_only(f["patch"]))


def text_page_change(f: dict) -> bool:
    """Один файл PR (запись API pulls/files) это новая или измененная текстовая страница сайта с видимой правкой. Режим
    файла (не симлинк) проверяет вызывающий, см. Gate.regular_file."""
    return (bool(TEXT_PAGE.fullmatch(f.get("filename") or "")) and f.get("status") in ("added", "modified")
            and not f.get("previous_filename") and isinstance(f.get("patch"), str) and bool(f["patch"]))


def test_only_change(f: dict) -> bool:
    """Один файл дельты (запись API compare) это правка обычного теста, которая не трогает прежние проверки: файл добавлен
    или изменен, patch есть, ни одна убранная строка не содержит проверку или объявление теста, в добавленных нет
    пропусков, тема файла не из раздела 2. Ослабление через подготовку данных машина не видит: его ищет приемщик."""
    name, patch = f.get("filename") or "", f.get("patch")
    if (f.get("previous_filename") or f.get("status") not in ("added", "modified") or not isinstance(patch, str)
            or not TEST_FILE.match(name) or name.startswith(FULL_PREFIXES) or FULL_TEST.search(name.rsplit("/", 1)[-1])):
        return False
    lines = patch.split("\n")
    gone = [x[1:] for x in lines if x.startswith("-")]
    came = [x[1:] for x in lines if x.startswith("+")]
    return (bool(came) and not any(TEST_WEAKENING.search(x) for x in came)
            and not any(TEST_ASSERT.search(x) or TEST_CASE.search(x) for x in gone))


def _t(value: str) -> str:
    return value.replace("Z", "+00:00")


_LEVEL_WORDS = {
    "легкий": "легкий", "легкая": "легкий", "легкого": "легкий", "облегченный": "легкий", "облегченного": "легкий",
    "средний": "средний", "средняя": "средний", "среднего": "средний",
    "полный": "полный", "полная": "полный", "полного": "полный",
}


def _levels_in(text: str) -> set[str]:
    return {_LEVEL_WORDS[w] for w in re.findall(r"[а-я]+", text.lower()) if w in _LEVEL_WORDS}


_LEVEL_HEADER = re.compile(r"^[\s#>*_`\-]*уровень приемки\b(.*)$", re.IGNORECASE)


def body_level(body: str | None) -> str:
    """Уровень из блока «Уровень приемки» описания PR. Блок это строка, которая начинается с фразы (после `#`, `*`, `>`,
    `-` и пробелов); фраза в середине строки обычного текста блоком не считается. Уровень берется из остатка строки или,
    если там слова уровня нет, из первой непустой строки ниже. Нет блока, в блоке два уровня сразу (шаблон «легкий /
    средний / полный») или непонятно: полный. Несколько блоков с разным уровнем: полный (автор не выбирает мягкий)."""
    lines = (body or "").replace("\r", "").split("\n")
    levels: list[str] = []
    for i, line in enumerate(lines):
        m = _LEVEL_HEADER.match(line)
        if not m:
            continue
        rest = m.group(1)
        if not _levels_in(rest):
            rest = next((x for x in lines[i + 1:i + 6] if x.strip()), "")
        found = _levels_in(rest)
        levels.append(next(iter(found)) if len(found) == 1 else "полный")
    return levels[0] if levels and len(set(levels)) == 1 else "полный"


@dataclass(frozen=True)
class Verdict:
    cid: int
    time: str  # время содержания комментария: updated_at (правка меняет время, порядок идет по нему)
    head: str
    role: str
    verdict: str
    level: str | None
    session: str | None
    carry_from: str | None = None
    number: tuple[int, int] | None = None
    delta_from: str | None = None  # строка `дельта=`: прежний head, с которого сессия посмотрела изменения
    codex: bool = False

    @property
    def order(self) -> tuple:
        # при равном времени отрицательный вердикт считается более поздним
        return (self.time, 1 if self.verdict == CHANGES else 0, self.cid)


def is_codex(comment: dict) -> bool:
    return (comment.get("performed_via_github_app") or {}).get("slug") == CODEX_APP_SLUG


def is_trusted(comment: dict) -> bool:
    """Автор комментария: доверенная учетная запись (логин и связь с репозиторием), пользователь, не чужое приложение."""
    user = comment.get("user") or {}
    app = comment.get("performed_via_github_app")
    return (user.get("login") in TRUSTED_LOGINS and comment.get("author_association") in TRUSTED_ASSOCIATIONS
            and user.get("type") in (None, "User") and (app is None or app.get("slug") in TRUSTED_APP_SLUGS))


NEAR_MISS = re.compile(r"(?i)\bhead\b.*\b(APPROVED|CHANGES REQUESTED|INCOMPLETE|ПРИНЯТО)\b|\b(APPROVED|CHANGES REQUESTED|INCOMPLETE)\b.*\bhead\b")


def parse_verdict(comment: dict) -> Verdict | None:
    """Вердикт из комментария или None. Только первая строка по строгому шаблону (цитата `> Проверка` не подходит),
    только доверенный автор."""
    if not is_trusted(comment):
        return None
    body = comment.get("body") or ""
    lines = body.replace("\r", "").split("\n")
    m = HEADER.match(lines[0])
    if not m:
        return None
    codex = is_codex(comment)
    if codex and m.group(5) == CARRY_ROLE:
        return None  # перенос вердиктов делает координатор Claude
    sessions, carries, numbers, deltas = set(), set(), set(), set()
    for line in lines[1:12]:
        if not line.strip():
            break
        if s := (CODEX_SESSION_LINE if codex else SESSION_LINE).match(line):
            sessions.add(s.group(1).lower())
        elif d := DELTA_LINE.match(line):
            deltas.add(d.group(1).lower())
        elif c := CARRY_LINE.match(line):
            carries.add(c.group(1).lower())
        elif n := NUMBER_LINE.match(line):
            numbers.add((int(n.group(1)), int(n.group(2))))
    role = "документы" if m.group(5) == "документы и решения" else m.group(5)
    if m.group(6):
        if {role, m.group(6)} != set(ROLES):
            return None  # составная роль только «документы»+«сломай» в любом порядке
        role = BOTH
    level = {"облегченный": "легкий"}.get(m.group(4), m.group(4))
    # две разные строки session=, перенос=, номер= или дельта= в одном вердикте не засчитываются: нельзя выбрать удобную
    return Verdict(
        cid=int(comment["id"]), time=_t(str(comment.get("updated_at") or comment.get("created_at") or "")),
        head=m.group(3).lower(), role=role, verdict=m.group(7), level=level,
        session=next(iter(sessions)) if len(sessions) == 1 else None,
        carry_from=next(iter(carries)) if len(carries) == 1 else None,
        number=next(iter(numbers)) if len(numbers) == 1 else None,
        delta_from=next(iter(deltas)) if len(deltas) == 1 and not codex else None, codex=codex,
    )


def header_hint(comment: dict) -> str:
    """Как должна выглядеть первая строка вердикта, который не разобран: из комментария берется то, что в нем нашлось."""
    first = (comment.get("body") or "").split("\n", 1)[0]
    low = first.lower()
    sha = re.search(r"(?<![0-9a-fA-F])" + SHA + r"(?![0-9a-fA-F])", first)
    roles = [r for r in ("сломай", "документы") if r in low]
    verdicts = {v for v in (APPROVED, CHANGES, INCOMPLETE) if v in first}
    level = _levels_in(low.split("уровень", 1)[1].split("|", 1)[0]) if "уровень" in low else set()
    return "Проверка | head %s%s | роль: %s | вердикт: %s" % (
        sha.group(0).lower() if sha else "<полный SHA>",
        " | уровень: %s" % next(iter(level)) if len(level) == 1 else "",
        "«%s»" % roles[0] if len(roles) == 1 else "<«сломай» или «документы»>",
        next(iter(verdicts)) if len(verdicts) == 1 else "<%s, %s или %s>" % (APPROVED, CHANGES, INCOMPLETE))


def author_sessions(pr: dict, commits: list[dict]) -> set[str]:
    """Сессии автора: ссылки claude.ai/code/session_... в описании PR и в сообщениях его коммитов (трейлер Claude-Session).
    Упоминание чужой сессии в тексте без такой ссылки автором ее не делает."""
    texts = [pr.get("body") or ""] + [((c.get("commit") or {}).get("message") or "") for c in commits]
    return {s.lower() for t in texts for s in SESSION_URL.findall(t)}


def skip_ci_places(pr: dict, commits: list[dict]) -> list[str]:
    """Где стоит метка пропуска CI: заголовок PR и сообщения коммитов (из них GitHub собирает squash-коммит).
    Описание PR в squash-коммит этого репозитория не входит и не смотрится."""
    auto = pr.get("auto_merge") or {}  # свой заголовок или текст, заданный при включении автослияния
    own = "%s\n%s" % (auto.get("commit_title") or "", auto.get("commit_message") or "")
    places = ["заголовке PR"] if SKIP_CI.search(pr.get("title") or "") else []
    places += ["тексте автослияния"] if SKIP_CI.search(own) else []
    return places + ["коммите %s" % c["sha"][:7] for c in commits
                     if SKIP_CI.search((c.get("commit") or {}).get("message") or "")]


# ---------------------------------------------------------------- API

class ApiError(Exception):
    pass


class RateLimited(ApiError):
    """GitHub ограничил запросы. Запас у всех workflow репозитория общий, его мог съесть и чужой (30.12.2026: сводка
    дорожной карты)."""


def limited(headers, body: str, now: float) -> tuple[float, str] | None:
    """Сколько секунд ждать и что сказать, если отказ это лимит запросов, иначе None (отказ в правах)."""
    def number(name: str) -> int | None:
        value = headers.get(name, "")
        return int(value) if value.isdigit() else None
    after, reset = number("Retry-After"), number("X-RateLimit-Reset")
    if after is not None:
        wait, what = float(after), "GitHub ограничил частоту запросов"
    elif number("X-RateLimit-Remaining") == 0 and reset is not None:
        wait, what = max(0.0, reset - now), "кончился часовой запас запросов GitHub (%s)" % number("X-RateLimit-Limit")
    elif "rate limit" in body.lower():  # GitHub назвал лимит, но срока не дал: по его правилам ждать не меньше минуты
        wait, what = 60.0, "GitHub ограничил частоту запросов"
    else:
        return None
    return wait, "%s, ждать до %s МСК, пересчет после ближайшего CI" % (what, time.strftime("%H:%M", time.gmtime(now + wait + 3 * 3600 + 59)))


class Api:
    def __init__(self, token: str, base: str = "https://api.github.com", repo: str = ""):
        self.token, self.base, self.repo = token, base.rstrip("/"), repo
        self.calls, self.left, self.waited = 0, "неизвестно", 0.0

    def request(self, method: str, path: str, params: dict | None = None, body: dict | None = None):
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        data = json.dumps(body).encode() if body is not None else None
        last: Exception | None = None
        for attempt in range(4):
            req = urllib.request.Request(url, data=data, method=method, headers={
                "Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "echo-review-gate",
                **({"Content-Type": "application/json"} if data is not None else {}),
            })
            self.calls += 1
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = resp.read()
                    self.left = "%s из %s" % (resp.headers.get("X-RateLimit-Remaining"), resp.headers.get("X-RateLimit-Limit"))
                    return (json.loads(raw) if raw else None), resp.headers
            except urllib.error.HTTPError as e:
                limit = limited(e.headers, e.read(2000).decode("utf-8", "replace"), time.time()) if e.code in (403, 429) else None
                if limit:
                    wait, last = limit[0] + 1, RateLimited(limit[1])
                    if self.waited + wait > LIMIT_WAIT:
                        raise last from None
                    self.waited += wait
                    time.sleep(wait)
                    continue
                if e.code < 500 and e.code != 429:
                    raise ApiError("%s %s: HTTP %d" % (method, path, e.code)) from None
                last = ApiError("%s %s: HTTP %d" % (method, path, e.code))
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last = ApiError("%s %s: %s" % (method, path, type(e).__name__))
            time.sleep(2 ** attempt)
        raise last or ApiError("%s %s" % (method, path))

    def get(self, path: str, params: dict | None = None):
        return self.request("GET", path, params)[0]

    def pages(self, path: str, params: dict | None = None, key: str | None = None) -> list:
        """Все страницы списка (по 100). key: поле с массивом в ответе-объекте. Больше MAX_PAGES страниц это ошибка:
        обрезанный список вердиктов или файлов недопустим."""
        out: list = []
        for page in range(1, MAX_PAGES + 1):
            data = self.get(path, {**(params or {}), "per_page": 100, "page": page})
            chunk = data[key] if key else data
            out.extend(chunk)
            if len(chunk) < 100:
                return out
        raise ApiError("%s: больше %d страниц" % (path, MAX_PAGES))

    def post(self, path: str, body: dict):
        return self.request("POST", path, body=body)[0]

    def patch(self, path: str, body: dict):
        return self.request("PATCH", path, body=body)[0]


# ---------------------------------------------------------------- расчет

@dataclass
class Result:
    state: str  # success | failure | pending
    title: str
    lines: list[str] = field(default_factory=list)


@dataclass
class Role:
    verdict: str  # APPROVED или CHANGES REQUESTED: последний решающий вердикт роли
    session: str | None
    order: tuple
    via: str  # "прямой", «перенос с <sha7>», «то же изменение на <sha7>» или «дельта с <sha7>»
    codex: bool = False  # PR целиком за эту роль смотрел Codex (корень цепочки дельт, см. root)
    root: str | None = None  # сессия, которая смотрела PR целиком: у вердикта без `дельта=` он сам, у дельты корень прежней
    origin: tuple = ()  # порядок исходного APPROVED; у прямого вердикта это его собственный order
    alt: "Role | None" = None  # APPROVED другого поставщика (Claude или Codex) после последнего отказа роли

    def options(self) -> list["Role"]:
        return [self] + ([self.alt] if self.alt else [])


class Gate:
    """Расчет по данным одного PR. Данные берутся один раз; запросы сравнения для переноса идут через api."""

    def __init__(self, api: Api, pr: dict, files: list[dict], commits: list[dict], comments: list[dict]):
        self.api, self.pr = api, pr
        self.head = pr["head"]["sha"].lower()
        self.paths = sorted({p for f in files for p in (f.get("filename"), f.get("previous_filename")) if p})
        # пути, легкие по содержанию (статические ресурсы, REVIEW-TIERS §1б); у переименованного файла прежний путь не входит
        self._regular: dict[str, bool] = {}
        cand = [f["filename"] for f in files
                if static_asset_change(f) or text_page_change(f) or screen_text_change(f)]
        self.light_paths = frozenset(cand) if len(cand) <= MAX_REGULAR_CHECKS and all(
            self.regular_file(n) for n in cand) else frozenset()
        # API отдает не больше 3000 файлов: если список короче числа файлов PR, часть путей не видна, уровень полный
        self.files_complete = len(files) == pr.get("changed_files", len(files))
        self.commits = commits
        self.commit_shas = {c["sha"].lower() for c in commits}
        self.author = author_sessions(pr, commits)
        self.notes: list[str] = []
        if not self.codex_ok(pr, commits) and any(is_codex(c) for c in comments):
            comments = [c for c in comments if not is_codex(c)]
            self.notes.append("вердикты Codex не засчитываются: это не PR Claude (нужна ветка %s и ссылка на сессию Claude в каждом коммите)" % CLAUDE_BRANCH)
        verdicts = [v for v in (parse_verdict(c) for c in comments) if v]
        near = [c for c in comments if is_trusted(c) and parse_verdict(c) is None
                and NEAR_MISS.search((c.get("body") or "").split("\n", 1)[0][:400])]
        self.near = any(self.head[:7] in (c.get("body") or "").split("\n", 1)[0].lower() for c in near)
        if near:
            self.notes.append("похожи на вердикт, но первая строка не по шаблону COORDINATION §3 (полный SHA, роль, вердикт), "
                              "не засчитаны: комментарии %s" % ", ".join(str(c["id"]) for c in near[-5:]))
            self.notes += ["комментарий %s: первая строка должна быть `%s`, вторая `session=<номер сессии>`" % (
                c["id"], header_hint(c)) for c in near[-5:]]
        self._carries: dict[str, list] = {}
        self._same: dict[str, list[str]] = {}
        self._changes: dict[str, tuple[str, dict] | None] = {}
        self._deltas: dict[tuple, str | None] = {}
        self._roots: dict[tuple, tuple[str, bool] | None] = {}
        self._roles: dict[tuple, dict[str, Role]] = {}
        self.verdicts = []
        for v in verdicts:
            if not v.session:
                self.notes.append("вердикт %d без единственной строки session=: не засчитан" % v.cid)
            elif v.session in self.author:  # session уже в нижнем регистре, как и author
                self.notes.append("вердикт %d от сессии автора PR: не засчитан (самоприемка запрещена)" % v.cid)
            else:
                self.verdicts.append(v)

    @staticmethod
    def codex_ok(pr: dict, commits: list[dict]) -> bool:
        """Codex может принимать этот PR: ветка Claude, и у каждого обычного коммита (не слияния) есть ссылка на сессию
        Claude. Коммиты Codex подписаны той же учетной записью и ссылки не несут, а в ветках `claude/`, которые заменяют
        PR Codex, они лежат как есть. Свой код Codex не принимает."""
        ordinary = [c for c in commits if len(c.get("parents") or []) < 2]
        return (str((pr.get("head") or {}).get("ref") or "").startswith(CLAUDE_BRANCH) and bool(ordinary)
                and all(SESSION_URL.search((c.get("commit") or {}).get("message") or "") for c in ordinary))

    def regular_file(self, path: str) -> bool:
        """Файл на head PR это обычный файл (`type: file` в contents API), а не симлинк, каталог или подмодуль. Любой
        сбой API это False (уровень остается по путям). Нужно, потому что запись pulls/files режима файла не содержит."""
        if path not in self._regular:
            try:
                data = self.api.get("/repos/%s/contents/%s" % (self.api.repo, urllib.parse.quote(path, safe="/")),
                                    {"ref": self.head})
                self._regular[path] = isinstance(data, dict) and data.get("type") == "file" and data.get("path") == path
            except (ApiError, KeyError, TypeError, AttributeError):
                self._regular[path] = False
        return self._regular[path]

    # --- уровень
    def level(self) -> tuple[str, list[str]]:
        floor = floor_level(self.paths, self.light_paths) if self.files_complete else "полный"
        declared = body_level(self.pr.get("body"))
        heads = set(self.lineage(self.head))
        raised = [v.level for v in self.verdicts if v.head in heads and v.level]
        level = max([floor, declared] + raised, key=RANK.__getitem__)
        info = ["уровень «%s» (по путям файлов не ниже «%s»%s, в описании PR «%s»%s)" % (
            level, floor, "" if self.files_complete else ": список файлов неполон", declared,
            ", приемщики: " + ", ".join(sorted(set(raised))) if raised else "")]
        lifted = sorted(p for p in self.light_paths if path_floor(p) != "легкий")
        if lifted and self.files_complete:
            info.append("легкий по содержанию (статические ресурсы §1б, страницы §1в, тексты экранов §1г): %s" % ", ".join(lifted[:10])
                        + (" и еще %d" % (len(lifted) - 10) if len(lifted) > 10 else ""))
        return level, info

    # --- принятые переносы и роли на SHA
    def carries_at(self, sha: str) -> list[tuple[Verdict, str]]:
        """Вердикты переноса на sha, прошедшие машинную проверку У4: (вердикт, прежний head). Результат кешируется."""
        if sha not in self._carries:
            ok = []
            for v in self.verdicts:
                if v.head == sha and v.role == CARRY_ROLE and v.verdict == APPROVED and v.carry_from and v.number:
                    why = self.carry_error(v.carry_from, sha, v.number)
                    if why:
                        self.notes.append("перенос %d не принят: %s" % (v.cid, why))
                    else:
                        ok.append((v, v.carry_from))
            self._carries[sha] = ok
        return self._carries[sha]

    def lineage(self, sha: str, depth: int = 0) -> list[str]:
        """sha и все прежние head, с которых вердикты перенесены на него (уровень, повышенный приемщиком, переносится тоже)."""
        heads = [sha] + self.same_heads(sha)
        if depth < MAX_CARRY_DEPTH:
            for h in tuple(heads):
                olds = [old for _, old in self.carries_at(h)]
                olds += [v.delta_from for v in self.verdicts if v.head == h and self.delta_ok(v)]
                for old in olds:
                    heads += self.lineage(old, depth + 1)
        return heads

    # --- само изменение PR на разных head (REVIEW-TIERS раздел 6, У8 и У9)
    def tree(self, sha: str) -> dict[str, tuple]:
        data = self.api.get("/repos/%s/git/trees/%s" % (self.api.repo, sha), {"recursive": "1"})
        if data.get("truncated") is not False:
            raise ApiError("дерево %s получено не целиком" % sha[:7])
        return {e["path"]: (e["mode"], e["sha"]) for e in data["tree"] if e["type"] != "tree"}

    def change(self, sha: str) -> tuple[str, dict] | None:
        """Изменение PR на этом head: общий предок с main и для каждого файла пара (было в предке, стало на head) из
        режима и blob. Пара, а не только «стало»: если main тоже правил файл, а при слиянии оставили версию PR, файл на
        head прежний, но PR теперь отменяет правку main. Сбой или неполный ответ API: None, вердикты не переносятся."""
        if sha not in self._changes:
            try:
                base = urllib.parse.quote(self.pr["base"]["ref"], safe="")
                cmp = self.api.get("/repos/%s/compare/%s...%s" % (self.api.repo, base, sha), {"per_page": 1})
                fork = cmp["merge_base_commit"]["sha"]
                was, now = self.tree(fork), self.tree(sha)
                self._changes[sha] = (fork, {p: (was.get(p), now.get(p)) for p in was.keys() | now.keys()
                                             if was.get(p) != now.get(p)})
            except (ApiError, KeyError, TypeError, AttributeError) as e:
                self._changes[sha] = None
                self.notes.append("изменение PR на %s не сверено (%s): вердикты с него не переносятся" % (
                    sha[:7], type(e).__name__))
        return self._changes[sha]

    def changed_paths(self, old: str, new: str) -> set[str] | None:
        """Файлы, у которых изменение PR на new отличается от old; None, если сверить нельзя. У PR с миграцией после
        слияния main сверка всегда отказывает: номер и родителя миграции приемщики смотрят заново."""
        a, b = self.change(old), self.change(new)
        if a is None or b is None or not a[1] or not b[1]:
            return None
        if a[0] != b[0] and any(p.startswith("app/migrations/") for p in a[1].keys() | b[1].keys()):
            return None
        return {p for p in a[1].keys() | b[1].keys() if a[1].get(p) != b[1].get(p)}

    def same_heads(self, sha: str) -> list[str]:
        """Прежние head с вердиктами, после которых в PR вошли только слияния (коммиты с двумя родителями) и само изменение
        PR осталось тем же до файла. Их вердикты, и положительные, и отрицательные, действуют на sha (У8)."""
        if sha not in self._same:
            order = [c["sha"].lower() for c in self.commits]
            merges = {c["sha"].lower() for c in self.commits if len(c.get("parents") or []) > 1}
            found: list[str] = []
            if sha in merges:
                end = order.index(sha)
                judged = {v.head for v in self.verdicts}
                near: list[str] = []
                for i in range(end - 1, -1, -1):
                    if order[i] in judged:
                        near.append(order[i])
                    if order[i] not in merges:
                        break
                found = [h for h in near[:MAX_SAME_HEADS] if self.changed_paths(h, sha) == set()]
            self._same[sha] = found
        return self._same[sha]

    def delta_ok(self, v: Verdict) -> bool:
        """Вердикт `дельта=` переносит вторую роль: APPROVED одной роли, не отозван той же сессией позже, проверка delta_error пройдена."""
        if not v.delta_from or v.verdict != APPROVED or v.role not in ROLES:
            return False
        if any(x.session == v.session and x.head == v.head and x.verdict != APPROVED and x.order > v.order
               for x in self.verdicts):
            return False
        key = (v.delta_from, v.head, v.role)
        if key not in self._deltas:
            self._deltas[key] = why = self.delta_error(*key)
            if why:
                self.notes.append("дельта с %s в вердикте %d не переносит вторую роль: %s" % (v.delta_from[:7], v.cid, why))
        return self._deltas[key] is None

    def withdrawn(self, role: str, session: str | None, origin: tuple) -> bool:
        """Нельзя переносить APPROVED роли, данный в момент origin: позже эта роль отказала (любая сессия) или та же сессия
        написала INCOMPLETE. Смотрятся все head, в том числе исчезнувшие из PR после переписывания ветки: отказ снимает
        только сама роль, а не слияние main и не чужая дельта."""
        return any(v.role in (role, BOTH) and v.order > origin
                   and (v.verdict == CHANGES or (v.verdict == INCOMPLETE and v.session == session)) for v in self.verdicts)

    def foreign_refusal(self, v: Verdict, role: str) -> bool:
        """Есть ли до v отказ этой роли от другой сессии, который никто не снял. Снимает более поздний APPROVED роли; если
        это APPROVED по дельте, то только от самой отказавшей сессии: другая видела лишь дельту."""
        mine = [x for x in self.verdicts if x.role in (role, BOTH) and x.order < v.order]
        return any(c.verdict == CHANGES and c.session != v.session and not any(
            a.verdict == APPROVED and a.order > c.order and (not a.delta_from or a.session == c.session) for a in mine)
            for c in mine)

    def root(self, v: Verdict, role: str, depth: int) -> tuple[str, bool] | None:
        """Кто смотрел PR целиком за эту роль: (сессия, это Codex). Вердикт без `дельта=` сам полная проверка. С `дельта=` он
        видел только правки, поэтому корень берется у прежнего head: до v роль его приняла и позже не отказала или отказ был
        от этой же сессии, и нет чужого неснятого отказа. None: целиком никто не смотрел, APPROVED в счет роли не идет."""
        if not v.delta_from:
            return v.session, v.codex
        key = (v.cid, role)
        if key not in self._roots:
            self._roots[key] = None
            order = [c["sha"].lower() for c in self.commits]
            if (depth < MAX_CARRY_DEPTH and v.delta_from in order and v.head in order
                    and order.index(v.delta_from) < order.index(v.head) and not self.foreign_refusal(v, role)):
                own = self.roles_at(v.delta_from, depth + 1).get(role)
                if own and own.root and own.order < v.order and (own.session == v.session or (
                        own.verdict == APPROVED and not self.withdrawn(role, own.session, own.origin))):
                    self._roots[key] = (own.root, own.codex)
            if self._roots[key] is None and v.verdict == APPROVED:
                self.notes.append("вердикт %d с `дельта=` за роль «%s» не засчитан: прежний head %s эта роль целиком не приняла "
                                  "или на нем чужой неснятый отказ; нужна полная проверка без строки `дельта=`" % (
                                      v.cid, role, v.delta_from[:7]))
        return self._roots[key]

    def delta_error(self, old: str, new: str, role: str) -> str | None:
        """Почему одной сессии мало для дельты old..new, или None (У9). Одна сессия принимает дельту, если та отдельным PR
        была бы легкого уровня: каждый файл PR, чье изменение поменялось, легкий по пути или по содержанию либо обычный
        тест с нетронутыми проверками (test_only_change). Содержание файлов легкого пути сверяет приемщик. Код в дельте
        смотрит роль «сломай»; роли «документы» хватает, когда поменялись только документы."""
        if old not in self.commit_shas or new not in self.commit_shas or old == new:
            return "это не прежний head этого PR"
        paths = self.changed_paths(old, new)
        if paths is None:
            return "изменение не сверено, нужны обе роли"
        if len(paths) > MAX_CARRY_FILES:
            return "изменилось больше %d файлов" % MAX_CARRY_FILES
        if floor_level(self.paths, self.light_paths) != "полный" and (body_level(self.pr.get("body")) == "полный" or any(
                v.level == "полный" for v in self.verdicts)):
            return "полный уровень назван по содержанию, а не по путям: путь файла его не показывает, нужны обе роли"
        if role != "сломай" and not all(p.endswith(".md") for p in paths):
            return "в дельте не только документы, ее принимает роль «сломай»"
        try:
            cmp = self.api.get("/repos/%s/compare/%s...%s" % (self.api.repo, old, new))
            if cmp["status"] != "ahead":
                return "прежний head не предок нового"
            entries = {f["filename"]: f for f in cmp["files"]}
        except (ApiError, KeyError, TypeError) as e:
            return "файлы дельты не получены: %s" % type(e).__name__
        for p in sorted(paths):
            f = entries.get(p)
            if f is None or f.get("previous_filename"):
                return "%s: правка не видна в сравнении head или файл переименован, нужны обе роли" % p
            if path_floor(p) == "легкий":
                continue
            if not ((static_asset_change(f) or text_page_change(f) or screen_text_change(f)
                     or test_only_change(f)) and self.regular_file(p)):
                return "%s относится к полному уровню, нужны обе роли" % p
        return None

    def roles_at(self, sha: str, depth: int = 0) -> dict[str, Role]:
        if (sha, depth) not in self._roles:
            self._roles[sha, depth] = self._roles_at(sha, depth)
        return self._roles[sha, depth]

    def _roles_at(self, sha: str, depth: int) -> dict[str, Role]:
        events: dict[str, list[Role]] = {r: [] for r in ROLES}
        incomplete: dict[str, list[Verdict]] = {r: [] for r in ROLES}
        heads = [sha] + self.same_heads(sha)
        for v in self.verdicts:
            if v.head not in heads or v.role not in ROLES + (BOTH,):
                continue
            via = "прямой" if v.head == sha else "то же изменение на %s" % v.head[:7]
            for r in (ROLES if v.role == BOTH else (v.role,)):
                if v.verdict == INCOMPLETE:
                    incomplete[r].append(v)
                    continue
                root = self.root(v, r, depth)
                if v.verdict == CHANGES or (root and (v.head == sha or not self.withdrawn(r, v.session, v.order))):
                    events[r].append(Role(v.verdict, v.session, v.order, via, bool(root and root[1]), root and root[0], v.order))
        direct_negative = {r for r in ROLES if any(e.verdict == CHANGES for e in events[r])}
        if depth < MAX_CARRY_DEPTH:
            for v, old in (x for h in heads for x in self.carries_at(h)):
                for role, base in self.roles_at(old, depth + 1).items():
                    # перенос не перекрывает отрицательный вердикт роли на новом head: его снимает только прямой APPROVED
                    if (base.verdict == APPROVED and role not in direct_negative
                            and not self.withdrawn(role, base.session, base.origin)):
                        events[role].append(Role(APPROVED, base.session, (v.time, 0, v.cid), "перенос с %s" % old[:7],
                                                 base.codex, base.root, base.origin))
            for v in self.verdicts:  # дельту приняла одна сессия: вторая роль остается за прежней, другой сессией
                if v.head not in heads or not self.delta_ok(v):
                    continue
                other = next(r for r in ROLES if r != v.role)
                base = self.roles_at(v.delta_from, depth + 1).get(other)
                if (base and base.verdict == APPROVED and other not in direct_negative and self.root(v, v.role, depth)
                        and not self.withdrawn(other, base.session, base.origin)):
                    events[other].append(Role(APPROVED, base.session, (v.time, 0, v.cid), "дельта с %s" % v.delta_from[:7],
                                              base.codex, base.root, base.origin))
        for r in ROLES:  # INCOMPLETE той же сессии позже ее APPROVED (прямого или перенесенного) отзывает его
            events[r] = [e for e in events[r] if not (e.verdict == APPROVED and any(
                i.session == e.session and i.order > e.order for i in incomplete[r]))]
        out = {}
        for r, e in events.items():
            if not e:
                continue
            top = out[r] = max(e, key=lambda x: x.order)
            if top.verdict == APPROVED:  # Codex и Claude приняли одну роль: годится любой из них, см. evaluate
                refusals = [x.order for x in e if x.verdict == CHANGES]
                top.alt = max((x for x in e if x.verdict == APPROVED and x.codex != top.codex
                               and all(x.order > o for o in refusals)), key=lambda x: x.order, default=None)
        return out

    # --- перенос вердиктов (У4, REVIEW-TIERS раздел 6): новый head это один коммит поверх прежнего, только номер решения
    def carry_error(self, old: str, new: str, number: tuple[int, int]) -> str | None:
        """Причина отказа в переносе или None. Условия У4: один коммит без слияния поверх принятого SHA, только
        измененные документы .md, в каждой измененной строке заменено только число OLD на NEW (строка о решении)."""
        a, b = number
        if old not in self.commit_shas or new not in self.commit_shas or old == new:
            return "перенос не между коммитами этого PR"
        if not (100 <= a <= 999 and 100 <= b <= 999 and a != b):
            return "номер решения должен быть трехзначным и разным"
        try:
            commit = self.api.get("/repos/%s/commits/%s" % (self.api.repo, new))
            if [p["sha"].lower() for p in commit.get("parents", [])] != [old]:
                return "head не единственный коммит поверх прежнего head (слияние main проверяет сессия приемки)"
            files = self.api.pages("/repos/%s/compare/%s...%s" % (self.api.repo, old, new), key="files")
        except (ApiError, KeyError, TypeError) as e:
            return "данные коммита не получены: %s" % type(e).__name__
        if not files or len(files) > MAX_CARRY_FILES:
            return "файлов 0 или больше %d" % MAX_CARRY_FILES
        pat = re.compile(r"(?<![0-9A-Za-z_])%d(?![0-9A-Za-z_])" % a)
        for f in files:
            name = f.get("filename", "")
            if f.get("status") != "modified" or "patch" not in f or f.get("previous_filename"):
                return "%s: не просто измененный файл с patch" % name
            if not (name.endswith(".md") and (name.startswith("docs/") or "/" not in name)):
                return "%s: не документ .md" % name
            lines = f["patch"].split("\n")
            gone = [x[1:] for x in lines if x.startswith("-")]
            came = [x[1:] for x in lines if x.startswith("+")]
            if len(gone) != len(came) or not gone:
                return "%s: добавлены или удалены строки" % name
            for was, now in zip(gone, came):
                if not pat.search(was) or pat.sub(str(b), was) != now:
                    return "%s: изменилось не только число %d -> %d" % (name, a, b)
                if name == "docs/DECISIONS.md":
                    if not was.startswith("%d." % a):
                        return "%s: число не в начале записи решения" % name
                elif "решени" not in was.lower():
                    return "%s: число вне строки о решении" % name
        return None

    # --- миграции: две головы alembic от параллельных PR (У2, У7 ворота целиком не проверяют, это единственное, что они держат)
    def stale_migrations(self) -> str | None:
        """У PR с миграцией: если main после ответвления изменил app/migrations, PR ждет слияния main (новый head, новые
        вердикты): номер и родитель миграции нужно сверить заново. Сбой API здесь это ошибка расчета (красная проверка)."""
        if not any(p.startswith("app/migrations/") for p in self.paths):
            return None
        base = urllib.parse.quote(self.pr["base"]["ref"], safe="")
        repo = self.api.repo
        # compare отдает файлы только первой страницей (до 300): список файлов не читаем, берем merge-base и последний
        # коммит main, трогавший app/migrations, и проверяем, что тот коммит не новее ответвления
        cmp = self.api.get("/repos/%s/compare/%s...%s" % (repo, self.head, base), {"per_page": 1})
        merge_base = ((cmp or {}).get("merge_base_commit") or {}).get("sha")
        if not merge_base:
            raise ApiError("compare не вернул merge_base_commit")
        latest = self.api.get("/repos/%s/commits" % repo, {"sha": self.pr["base"]["ref"], "path": "app/migrations", "per_page": 1})
        if not latest:
            return None
        sha = latest[0]["sha"]
        if sha == merge_base:
            return None
        rel = self.api.get("/repos/%s/compare/%s...%s" % (repo, sha, merge_base), {"per_page": 1})
        status = (rel or {}).get("status")
        if status in ("ahead", "identical"):  # коммит main с миграциями не новее ответвления
            return None
        return "main изменил app/migrations после ответвления (последний коммит %s): влейте main и сверьте номер и родителя миграции" % sha[:7]

    # --- итог
    def evaluate(self) -> Result:
        level, info = self.level()
        roles = self.roles_at(self.head)
        lines = list(info)
        for r in ROLES:
            x = roles.get(r)
            lines.append("роль «%s»: %s" % (r, "нет вердикта на этом head" if not x else "%s (%s, %s)" % (
                x.verdict, x.session, x.via)))
        negative = [r for r in ROLES if r in roles and roles[r].verdict == CHANGES]
        approved = {r: roles[r] for r in ROLES if r in roles and roles[r].verdict == APPROVED}
        lines.extend(self.notes)
        skip = skip_ci_places(self.pr, self.commits)
        if skip:
            return Result("failure", "метка пропуска CI в %s" % ", ".join(skip[:3]), lines + [
                "уберите метку из заголовка PR (затем пересчитайте ворота вручную); из сообщения коммита: переписать "
                "коммит в новой ветке своего PR (REVIEW-TIERS §8)"])
        if negative:
            return Result("failure", "есть CHANGES REQUESTED: роль «%s»" % "», «".join(negative), lines)
        # Codex принимает не больше одной роли: на любом уровне хотя бы одну роль PR целиком смотрела сессия Claude
        pairs = [(a, b) for a in approved["сломай"].options() for b in approved["документы"].options()
                 if not (a.codex and b.codex)] if len(approved) == 2 else []
        if level == "легкий":
            ok = any(not x.codex for role in approved.values() for x in role.options())
            need = "нужен один APPROVED (любая роль) на head %s" % self.head[:7]
        elif level == "средний":
            ok, need = bool(pairs), "нужны APPROVED ролей «сломай» и «документы» (допустима одна сессия) на head %s" % self.head[:7]
        else:
            # разные и сами сессии, и корни: PR целиком смотрели две сессии, а не одна вместе с проверкой дельты
            ok = any(a.session != b.session and a.root != b.root for a, b in pairs)
            need = "нужны APPROVED ролей «сломай» и «документы» от двух разных сессий на head %s" % self.head[:7]
        if ok:
            stale = self.stale_migrations()
            if stale:
                lines.append(stale)
                return Result("pending", "приемка набрана, но " + stale, lines)
            return Result("success", "приемка набрана: уровень «%s»" % level, lines)
        if approved and all(x.codex and not x.alt for x in approved.values()):
            lines.append("приняли только сессии Codex: хотя бы одну роль должна принять сессия Claude")
        return Result("pending", "ждет приемки: " + need + ("; есть вердикт не по форме" if self.near else ""), lines)


# ---------------------------------------------------------------- отчет: статус коммита «Приемка»

class Reporter:
    """Пишет результат статусом коммита (commit status) с контекстом «Приемка», а не check run (решение 853).

    Почему не check run. Check run, созданный через API с GITHUB_TOKEN, GitHub кладет в любой существующий набор
    проверок (check suite) GitHub Actions на этом коммите, выбрать набор нельзя. Обязательные проверки ruleset
    учитывают только последний набор каждого workflow: если проверка попала в набор workflow, который на том же коммите
    запускался еще раз (например, «Запрет автозакрытия задач» на opened и edited), зеленая «Приемка» не засчитывается и в
    интерфейсе остается Expected (документация GitHub «Troubleshooting required status checks», раздел «Check runs
    created with GITHUB_TOKEN stay Expected»; PR 850: все четыре проверки в наборе 135793523316 старшего запуска).
    Статус коммита в наборы не входит. Источник тот же: GITHUB_TOKEN = приложение GitHub Actions (ACTIONS_APP_ID).

    Порядок расчетов. Каждый расчет сначала ставит статус pending с описанием BEGIN (его id растет со временем), затем
    читает данные и перед итоговой записью смотрит статусы «Приемка» этого SHA: если есть более поздний BEGIN другого
    расчета, итог не пишется (тот расчет прочитал данные позже и запишет свой). Так побеждает расчет, начатый последним,
    а не закончившийся последним."""

    def __init__(self, api: Api, run_url: str):
        self.api, self.run_url = api, run_url

    def _post(self, sha: str, state: str, description: str) -> int:
        status = self.api.post("/repos/%s/statuses/%s" % (self.api.repo, sha), {
            "state": state, "context": CHECK_NAME, "description": description[:STATUS_DESCRIPTION_MAX],
            "target_url": self.run_url})
        return int(status["id"])

    def post(self, sha: str, res: Result) -> int:
        return self._post(sha, res.state, res.title)

    def begin(self, sha: str) -> int:
        return self._post(sha, "pending", BEGIN)

    def _statuses_after(self, sha: str, my_id: int) -> list[dict]:
        """Статусы «Приемка» этого SHA с id больше my_id. API отдает статусы от новых к старым: чтение идет по страницам
        и останавливается на первой странице, где встретился id не больше my_id."""
        out = []
        for page in range(1, MAX_PAGES + 1):
            chunk = self.api.get("/repos/%s/commits/%s/statuses" % (self.api.repo, sha), {"per_page": 100, "page": page}) or []
            for st in chunk:
                if st.get("context") == CHECK_NAME and int(st.get("id", 0)) > my_id:
                    out.append(st)
            if len(chunk) < 100 or any(int(st.get("id", 0)) <= my_id for st in chunk):
                return out
        raise ApiError("статусы %s: больше %d страниц" % (sha[:7], MAX_PAGES))

    def newer_begin(self, sha: str, my_id: int) -> bool:
        """Есть ли BEGIN «Приемка» новее my_id (другой расчет начат позже)."""
        return any(st.get("description") == BEGIN for st in self._statuses_after(sha, my_id))

    def finish(self, sha: str, my_id: int, res: Result) -> bool:
        """Итог расчета my_id. False: не записан, потому что начат более новый расчет.

        Между проверкой newer_begin и записью итога нет атомарности (запись к тому же повторяется при 5xx): более новый
        расчет может успеть записать свой итог раньше, и тогда последним окажется устаревший итог этого расчета. После
        записи это проверяется: если более новый расчет начат и уже записал итог до нашего, ставится pending «гонка
        расчетов», а не устаревший итог (слияние ждет пересчета; приемка «сломай» PR 853, Ж1)."""
        if self.newer_begin(sha, my_id):
            return False
        mine = self.post(sha, res)
        later = self._statuses_after(sha, my_id)
        begins = [int(st["id"]) for st in later if st.get("description") == BEGIN and int(st["id"]) < mine]
        if begins and any(min(begins) < int(st["id"]) < mine and st.get("description") != BEGIN for st in later):
            self._post(sha, "pending", RACE)
        return True

    def retire_legacy_check_runs(self, sha: str) -> list[str]:
        """Прежние проверки «Приемка» (check run) на этом SHA, не завершенные зеленым или нейтральным, закрываются как
        neutral: если check run и статус с одним именем обязательны, проходить должны оба (документация GitHub), а
        оставшийся in_progress от прежней схемы держал бы PR. Итог теперь несет только статус. Сбой здесь не мешает
        расчету: он пишется в журнал."""
        notes = []
        try:
            runs = self.api.get("/repos/%s/commits/%s/check-runs" % (self.api.repo, sha),
                                {"check_name": CHECK_NAME, "filter": "all", "per_page": 100}).get("check_runs", [])
        except (ApiError, AttributeError) as e:
            return ["прежние проверки «Приемка» не прочитаны: %s" % type(e).__name__]
        for run in runs:
            if run.get("name") != CHECK_NAME or (run.get("app") or {}).get("id") != ACTIONS_APP_ID:
                continue
            if run.get("status") == "completed" and run.get("conclusion") in ("success", "neutral", "skipped"):
                continue
            try:
                done = self.api.patch("/repos/%s/check-runs/%d" % (self.api.repo, int(run["id"])), {
                    "status": "completed", "conclusion": "neutral", "output": {
                        "title": "заменена статусом «Приемка»",
                        "summary": "Итог ворот приемки теперь статус коммита «Приемка» (решение 853)."}}) or {}
                if done.get("conclusion") == "neutral":
                    notes.append("прежняя проверка %s закрыта как neutral" % run["id"])
                else:  # GitHub может молча не изменить завершенную проверку: тогда она держит PR, пишем это явно
                    notes.append("прежняя проверка %s не изменилась (conclusion %s): она держит PR, нужен аварийный выход"
                                 " или новый коммит" % (run["id"], done.get("conclusion")))
            except ApiError as e:
                notes.append("прежняя проверка %s не закрыта: %s" % (run["id"], e))
        return notes


def report_lines(number: int, head: str, res: Result) -> str:
    """Подробности расчета для журнала запуска и сводки задания (ссылка из статуса ведет на запуск)."""
    out = ["### PR %d, head %s: %s" % (number, head[:7], res.title)] + ["- " + x for x in res.lines]
    out.append("")
    out.append("Ворота проверяют форму вердиктов, а не независимость: все комментарии пишет одна учетная"
               " запись (docs/REVIEW-TIERS.md, раздел 8).")
    return "\n".join(out)


def write_summary(text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text[:60000] + "\n\n")


def evaluate_pr(api: Api, number: int, default_branch: str, reporter: Reporter) -> str:
    """Один PR: пересчитать и записать. Возвращает строку для журнала."""
    pr = api.get("/repos/%s/pulls/%d" % (api.repo, number))
    if pr["state"] != "open" or pr["base"]["ref"] != default_branch:
        return "PR %d: не открыт или база не %s, пропуск" % (number, default_branch)
    head = pr["head"]["sha"].lower()
    my_id = reporter.begin(head)
    try:
        files = api.pages("/repos/%s/pulls/%d/files" % (api.repo, number))
        commits = api.pages("/repos/%s/pulls/%d/commits" % (api.repo, number))
        comments = api.pages("/repos/%s/issues/%d/comments" % (api.repo, number))
        res = Gate(api, pr, files, commits, comments).evaluate()
        if pr.get("draft"):  # слияние черновика невозможно и без ворот; пометка снимается пересчетом после готовности
            res.lines.append("PR в черновике: слияние невозможно, пока он не помечен готовым")
        if res.state == "success" and not pr.get("auto_merge") and not pr.get("draft"):
            # Ворота сами автослияние не включают: слияние от GITHUB_TOKEN не запускает push-задания main (CI, «Выкат»).
            # Включает автор при открытии PR или приемщик после вердикта (решение 853); здесь только видно, что не включено.
            res.title += "; автослияние не было включено"
            res.lines.append("автослияние не включено: включите `gh api -X PUT repos/<repo>/pulls/<N>/ccr/auto_merge -f "
                             "merge_method=squash` (PR без app/migrations/; с миграцией включает координатор, решение 799 (4))")
        res.lines.extend(reporter.retire_legacy_check_runs(head))
        again = api.get("/repos/%s/pulls/%d" % (api.repo, number))
        if again["head"]["sha"].lower() != head:
            return "PR %d: head сменился во время расчета, результат %s для %s не записан" % (number, res.state, head[:7])
        written = reporter.finish(head, my_id, res)
        details = report_lines(number, head, res)
        write_summary(details)
        if not written:
            return "PR %d head %s: начат более новый расчет, итог %s не записан\n%s" % (number, head[:7], res.state, details)
        return "PR %d head %s: %s, %s\n%s" % (number, head[:7], res.state, res.title, details)
    except Exception as e:  # любой сбой: красный статус, а не старый зеленый результат
        res = Result("failure", "%s: %s" % (FAILED, e if isinstance(e, RateLimited) else
                                            type(e).__name__ + "; повторите запуском «Ворота приемки»"))
        try:
            reporter.finish(head, my_id, res)
        except RateLimited:  # чтение закрыто, а запись GitHub при этом принимал (30.12.2026): причина видна в самом PR
            with contextlib.suppress(Exception):
                reporter.post(head, res)
        except Exception:
            pass
        raise


def missed(api: Api, default_branch: str, now: float) -> list[int]:
    """PR, которым нужен новый расчет после сорванного: их событие уже прошло, и сами они ждали бы вечно. Сорванных
    запусков ворот за SWEEP_WINDOW нет: один запрос и пустой список. Иначе PR, у которых «Приемка» не записана после
    последнего сорванного запуска, застряла на начале расчета, записана сбоем или гонкой расчетов."""
    def stamp(age: float) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - age))
    broken = api.get("/repos/%s/actions/workflows/review-gate.yml/runs" % api.repo, {"status": "failure", "per_page": 1})
    failed = max((r["updated_at"] for r in broken["workflow_runs"]), default="")
    if failed < stamp(SWEEP_WINDOW):
        return []
    out = []
    for p in api.pages("/repos/%s/pulls" % api.repo, {"state": "open", "base": default_branch}):
        seen = api.get("/repos/%s/commits/%s/statuses" % (api.repo, p["head"]["sha"]), {"per_page": 100})
        last = next((s for s in seen if s.get("context") == CHECK_NAME), None)  # от новых к старым
        text = (last or {}).get("description") or ""
        if (last is None or last["created_at"] <= failed or text.startswith(FAILED) or text == RACE
                or text == BEGIN and last["created_at"] < stamp(STUCK)):
            out.append(p["number"])
    return out


def may_have_migration(api: Api, number: int) -> bool:
    """Есть ли у PR миграция. Файлы не прочитаны: считаем, что есть, пересчет безопаснее пропуска."""
    try:
        files = api.pages("/repos/%s/pulls/%d/files" % (api.repo, number))
        return any((p or "").startswith("app/migrations/") for f in files
                   for p in (f.get("filename"), f.get("previous_filename")))
    except Exception:  # любой сбой чтения одного PR не должен оставить остальные без пересчета
        return True


def target_prs(api: Api, event_name: str, event: dict, default_branch: str, manual: str) -> Iterable[int]:
    if event_name == "issue_comment":
        issue = event.get("issue") or {}
        return [int(issue["number"])] if issue.get("pull_request") is not None else []
    if event_name == "workflow_run":
        run = event.get("workflow_run") or {}
        sha = str(run.get("head_sha", "")).lower()
        if run.get("event") != "pull_request" or not re.fullmatch(SHA, sha):
            return []
        prs = api.get("/repos/%s/commits/%s/pulls" % (api.repo, sha)) or []
        return [p["number"] for p in prs if p.get("state") == "open" and p["head"]["sha"].lower() == sha
                and p["base"]["ref"] == default_branch]
    if event_name == "workflow_dispatch":
        if manual.strip():
            return [int(manual)]
        return [p["number"] for p in api.pages("/repos/%s/pulls" % api.repo, {"state": "open", "base": default_branch})]
    if event_name == "push":
        # В main влита миграция (фильтр путей в review-gate.yml): у открытых PR с миграцией «Приемка» должна снова ждать
        # (stale_migrations), иначе автослияние сольет вторую голову alembic (#801, С1). PR без миграции не трогаем: итог
        # тот же, а pending на время расчета снимал автослияние у PR, который GitHub в эту секунду сливал (PR 1989).
        if event.get("ref") != "refs/heads/" + default_branch:
            return []
        opened = api.pages("/repos/%s/pulls" % api.repo, {"state": "open", "base": default_branch})
        # по одному: PR с миграцией начинает ждать сразу, как найден, а не после чтения всех остальных
        return (p["number"] for p in opened if may_have_migration(api, p["number"]))
    return []


def main() -> int:
    repo = os.environ["GITHUB_REPOSITORY"]
    api = Api(os.environ["GITHUB_TOKEN"], os.environ.get("GITHUB_API_URL", "https://api.github.com"), repo)
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as fh:
        event = json.load(fh)
    default_branch = (event.get("repository") or {}).get("default_branch") or "main"
    run_url = "%s/%s/actions/runs/%s" % (os.environ.get("GITHUB_SERVER_URL", "https://github.com"), repo,
                                         os.environ.get("GITHUB_RUN_ID", ""))
    manual = os.environ.get("INPUT_PR", "")
    if manual.strip() and not manual.strip().isdigit():
        print("вход pr должен быть числом", file=sys.stderr)
        return 1
    name = os.environ["GITHUB_EVENT_NAME"]
    done: list[int] = []
    failed = 0
    try:
        for n in target_prs(api, name, event, default_branch, manual):
            done.append(n)
            try:
                print(evaluate_pr(api, n, default_branch, Reporter(api, run_url)))
            except Exception as e:
                failed += 1
                print("::error::PR %d: сбой расчета: %s: %s" % (n, type(e).__name__, e))
    except RateLimited as e:
        print("::error::список PR не прочитан: %s" % e)
        return 1
    if not done:
        print("Нет PR для расчета")
    if name == "workflow_run" and not failed:
        sweep(api, default_branch, run_url, done)
    print("Запросов к GitHub: %d, осталось до конца часа: %s" % (api.calls, api.left))
    return 1 if failed else 0


def sweep(api: Api, default_branch: str, run_url: str, done: list[int]) -> None:
    """Досчитать пропущенные PR (missed). Сбой здесь запуск не красит: по красному запуску missed ищет пропущенных, и PR,
    который не считается никогда, гонял бы по кругу все остальные."""
    try:
        for n in missed(api, default_branch, time.time()):
            if n in done:
                continue
            try:
                print("после сорванного расчета: " + evaluate_pr(api, n, default_branch, Reporter(api, run_url)))
            except RateLimited:
                raise
            except Exception as e:
                print("::warning::PR %d: сбой расчета: %s: %s" % (n, type(e).__name__, e))
    except Exception as e:
        print("::warning::пропущенные PR не досчитаны: %s: %s" % (type(e).__name__, e))


if __name__ == "__main__":
    sys.exit(main())
