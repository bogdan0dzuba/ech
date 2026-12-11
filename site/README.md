# Сайт echo-ai.tech (заглушка с блогом)

Статический сайт: главная (лендинг в стиле AthenaHQ, `lib/home.mjs`, форма бесплатного аудита и переключатели в `assets/site.js`, шрифт Manrope в `assets/fonts`, лицензия OFL рядом), кейс lida-ai.ru, блог, кабинет (страница «скоро»), контакты, политика, демо кабинета. Решение 5 в docs/DECISIONS.md: собирается в Actions, Caddy раздает файлы, Node.js на сервере нет.

## Сборка
```
cd site && npm ci && npm test && npm run build   # результат в site/dist
```
Выкат (тред «Выкаты», deploy.yml): положить содержимое `site/dist` в каталог релиза и раздавать Caddy для `echo-ai.tech`. Нужно: `file_server`, 404 из `/404.html` (`handle_errors`), сжатие `encode zstd gzip`. Кабинет `app.echo-ai.tech` отдельный сайт и сюда не входит.

## Настройки сборки (переменные окружения, секретов нет)
| Переменная | Что делает |
|---|---|
| `SITE_INDEX=1` | открыть индексацию (без нее на всех страницах noindex). Сборка падает, пока не заданы контакты и оператор |
| `CONTACT_EMAIL`, `CONTACT_TELEGRAM` | контакты на главной и в «Контактах» |
| `OPERATOR_NAME`, `OPERATOR_INN` | оператор данных для политики и контактов |
| `METRIKA_ID` | номер счетчика Яндекс Метрики; подключается в одном месте (`lib/layout.mjs`, функция `metrika`) |
| `AUDIT_API` | https-адрес сервера бесплатного аудита без пути (например `https://api.echo-ai.tech`). Пусто = форма ничего не отправляет и честно пишет, что проверка скоро откроется. |

## Блог: статья это файл
Кладите `content/echo-ai/blog/NN-slug.md` с front matter:
```
---
title: "Ключ в начале, 50-60 символов"
description: "До 160 символов"
date: 2026-12-10        # будущая дата = опубликуется со сборкой после этой даты
updated: 2026-12-12     # необязательно
status: published       # draft не публикуется
---
Текст с заголовками второго уровня (## ...). Заголовок первого уровня берется из title.
```
Сборка падает на: нет полей, title не 50-60 символов, description длиннее 160, буква «ё», `#` в теле, дубль slug. Сырой HTML в тексте экранируется. Попадают в `/blog/<slug>/`, `sitemap.xml`, `llms.txt`, JSON-LD BlogPosting.
Статья с будущей датой выйдет только со сборкой после этой даты (дата по Москве). Автоматической пересборки по расписанию пока нет: ее добавляет тред «Выкаты» вместе с deploy.yml, иначе ставьте дату не позже дня выката.

## Разметка
JSON-LD (Organization, WebSite, WebPage, BreadcrumbList, Blog, BlogPosting, ContactPage), Open Graph, canonical, title и description, `robots.txt`, `sitemap.xml`, `llms.txt`.

## Блог клиента на его поддомене (Issue #105)
Отдельный запуск, не часть сайта echo-ai.tech: `node client-blog.mjs --config client.json --articles <каталог статей клиента> --out <корень> [--today ГГГГ-ММ-ДД]`.
Поля настроек, правила записи и изоляции: docs/ARCHITECTURE.md, раздел «Блог на поддомене клиента». Стили: `client-assets/blog.css`. Тесты: `npm test` (файл `test/client-blog.test.mjs`, статьи для проверки в `test/fixtures/client-articles`).


## Форма бесплатного аудита
Поле «Адрес вашего сайта» и кнопка «Проверить сайт бесплатно» на главной (первый экран и финальный блок). `assets/site.js` при заданном `AUDIT_API`:
1. `POST /public/audit {url}`, затем опрос `GET /public/audit/{key}` (до 150 секунд, пока идет обход страниц), без cookie (`credentials: omit`).
2. Диагностика SEO и GEO (API v2): оценки SEO и GEO с пояснением, ошибки и предупреждения, 3 главные проблемы, группы «GEO» и «Сайт целиком» (видна треть проверок), «SEO по страницам» (первые 10 страниц), прогресс обхода, ссылка на PDF открытой части.
3. Окно «Полный отчет» (Telegram или телефон + согласие) открывается после скачивания PDF или по кнопке, и только если на сайте есть согласие (`SITE.auditConsent`, `auditConsentVersion`, `auditPrivacy` в config.mjs) и сервер отвечает `lead.open = true` с той же версией согласия. Затем `POST /public/audit/{key}/lead` и показ полного отчета.
4. Ключ отчета хранится в localStorage (`echo-audit`), на главной появляется ссылка «Показать прошлый отчет».

Сервер должен отдавать PDF с `Content-Disposition: attachment` и открывать заголовок `Retry-After` для CORS (`Access-Control-Expose-Headers`). Согласие оформляется отдельной страницей `/soglasie/` (152-ФЗ с 01.09.2025); без него контакты не собираются.
