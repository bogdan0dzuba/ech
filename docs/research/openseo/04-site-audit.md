# 04. Технический аудит сайтов: OpenSEO и Echo AI

OpenSEO коммит 90ec204eea64ac7ee6347f01ddd50f3c8edbd246, Echo AI main a408532, 18.12.2026. Метки: **факт** (в коде), **предположение**, **рекомендация**.

**Ссылки.** `O:путь:Ln` = `https://github.com/every-app/open-seo/blob/90ec204eea64ac7ee6347f01ddd50f3c8edbd246/путь#Ln`; `E:путь:Ln` = `https://github.com/bogdan0dzuba/ech/blob/a408532/путь#Ln`. Сокращения путей OpenSEO: `LA`=src/server/lib/audit, `W`=src/server/workflows, `FA`=src/server/features/audit, `SH`=src/shared. Echo: `echo_api/`=app/echo_api/.

**Главное (факты).**
1. В OpenSEO 33 типа находок (`O:SH/audit-issues.ts:L21-285`): 4 служебные (обход остановлен) и 29 проверок; важность 3 уровня (critical 4, warning 20, info 9), балла здоровья нет. У Echo: 14 проверок страницы, 8 проверок сайта, 5 GEO, 18 пунктов плана оптимизации, оценки SEO и GEO 0-100.
2. Сила OpenSEO в масштабе и устойчивости обхода (до 10 000 страниц, Durable Object, рендеринг JS, классы блокировок), а не в числе проверок. Для услуги под ключ на сайтах до сотен страниц у нас покрыто больше половины полезного.
3. Не хватает и дешево переносится (S): дубли description и содержимого, пропуск заголовков, canonical в заголовке Link, цикл переадресаций, страница без ссылок, признак JS-оболочки, исключаемые пути.
4. hreflang, структурированные данные, Open Graph OpenSEO только собирает (`LA/page-analyzer.ts:L141,L263,L340-357`), репортеры их не читают. У нас разметка проверяется глубже.
5. Спецификация 0009 пишет окно параллельности 5-40, код: максимум 2 (`LA/crawl-window.ts:L239-244`), пауза между стартами не меньше 1 с (`LA/crawl-throttle.ts:L25`): не выше около 1 страницы в секунду. Верить коду.

---

## 1. Что есть в OpenSEO

### A1. Реестр проверок (33 типа)
Реестр `O:SH/audit-issues.ts:L21-285`; важность пишется в строку находки (`O:FA/repositories/auditIssueWrites.ts:L27`). Пороги `O:LA/issues/page-reporters.ts:L27-33`: title 10-60 знаков, description 70-160, тонкий контент меньше 150 слов, ответ медленнее 1500 мс, глубина 5 и больше. Порядок (`page-reporters.ts:L50-186`): класс blocked/rate_limited/error завершает разбор (L57-67); 5xx, 4xx (L69-76); 3xx пропуск (L78); slow-response (L82); не HTML выход (L88); noindex, canonical, глубина (L92-116); JS-оболочка выход (L120); title, description, H1, заголовки, контент, alt, ссылки.

| id (L реестра) | Условие | Важность |
|---|---|---|
| blocked-page (22) | 401/403, cf-mitigated, 202, заглушка защиты, 503 с маркерами (`LA/classify-fetch.ts:L370-394`) | critical |
| server-error (77) | статус 5xx | critical |
| broken-internal-link (85) | ссылка на обойденный URL со статусом 400+, класс ok (`FA/scratchpad-sql.ts:L100-114`), до 2000 на аудит | critical |
| missing-title (93) | пустой title | critical |
| javascript-rendering-suspected (30) | корень приложения + script + меньше 20 слов + нет заголовков, ссылок, картинок (`page-analyzer.ts:L347-353`) | warning |
| rate-limited-page (38) | 429 после одного повтора | warning |
| crawl-rate-limited (46), crawl-time-limit (54, 22 ч при рендере), crawl-credits-exhausted (61), crawl-page-limit (69) | обход остановлен, часть URL не взята | warning |
| broken-page (101) | 4xx | warning |
| duplicate-title (109), duplicate-meta-description (117) | точная строка у 2+ страниц (`LA/issues/multipage-checks.ts:L274-292,L335-342`) | warning |
| duplicate-content (125) | sha256 видимого текста, слов больше 0 (L343-346) | warning |
| missing-meta-description (133), missing-h1 (141), multiple-h1 (149) | пусто; нет H1; больше одного H1 | warning |
| redirect-chain (157) | 2+ переадресаций подряд (`hops.length>2`, L397) | warning |
| redirect-loop (165) | цикл, включая цикл без головы (L390,L408-426) | warning |
| canonical-conflict (173) | canonical в HTML не равен canonical в заголовке Link (`page-reporters.ts:L99-108`) | warning |
| thin-content (181) | индексируемая, меньше 150 слов | warning |
| images-missing-alt (189) | у img нет атрибута alt; alt="" допустим (`W/site-audit-workflow-helpers.ts:L295-298`) | warning |
| orphan-page (197) | см. A9 | warning |
| no-outgoing-links (205) | индексируемая страница без ссылок | warning |
| title-too-long (213) / -short (221) | больше 60 / меньше 10 | info |
| meta-description-too-long (229) / -short (237) | больше 160 / меньше 70 | info |
| heading-order-skip (245) | уровень глубже предыдущего больше чем на 1 (`page-reporters.ts:L43-48`) | info |
| slow-response (253) | больше 1500 мс | info |
| noindex-page (261) | подстрока noindex в meta robots или X-Robots-Tag (`W/site-audit-workflow-helpers.ts:L248-252`) | info |
| canonicalized-page (269) | эффективный canonical (HTML, иначе заголовок) не равен URL | info |
| deep-page (277) | глубина клика 5 и больше | info |

Не проверяется вообще (поиск по `src`): hreflang, структурированные данные, OG, viewport, lang, HTTPS, mixed content, размер страницы, nofollow, цель canonical, карта против обхода, ссылки на переадресации, внешние битые ссылки, ИИ-роботы. Тесты: около 100 кейсов; каждый тип покрыт стендом (A17).

### A2-A6. Алгоритм обхода
- **Классы ответа** `ok|blocked|rate_limited|error` на страницу (`LA/classify-fetch.ts:L370`; 429 проверяется раньше cf-mitigated). Ноль прочитанных страниц при отказах = статус `refused` (`SH/audit-status.ts:L25`). Цели `blocked` не считаются битыми ссылками (`scratchpad-sql.ts:L106`).
- **robots.txt** (`LA/discovery.ts`): с корня, до 5 переходов с проверкой SSRF на каждом (L83-116), срок 10 с, до 500 КБ (L28), на 429 один повтор (L62-67); нет файла или сбой = «все разрешено» (L132); библиотека `robots-parser`, User-Agent `OpenSEO-Audit/1.0`, своя группа сильнее `*` (L136-142). Crawl-delay не читается (поиск по `src` пуст).
- **Sitemap** (L359-488): `${prefix}/sitemap.xml`, строки Sitemap из robots, `/sitemap.xml`; вложенность до 3, до 300 документов, параллельно 5, документ до 10 МБ, таймаут 15 с, один повтор; лимит URL `min(max(maxPages*20,500),50000)`; lastmod и priority не используются.
- **Frontier** в Durable Object (SQLite: frontier, page_links, page_mirror, `FA/scratchpad-sql.ts:L21-50`). Порядок выдачи (L65-74): сначала найденные по ссылкам (есть глубина), потом только из карты; страница вне карты берется, пока остаток бюджета покрывает все ожидающие страницы карты (защита от ловушек вроде тегов и фильтров). Глубина ребенка = родитель + 1, у переадресации та же (`W/siteAuditWorkflowPersist.ts:L89-108`). Ссылка в очередь: тот же origin (www и без www одно), публичный адрес, не файл-ресурс (`LA/url-utils.ts:L200-239`), robots разрешает. Нормализация: без фрагмента, параметры отсортированы, utm_*/gclid/fbclid/srsltid убраны, слеш сохраняется (L12-79). Лимиты: до 1000 ссылок на странице (в хранилище 500), до 20 000 новых URL за пакет, страниц 10-10 000, бесплатно до 50 (`SH/audit-limits.ts:L3-6`). Пачка 200 URL, мягкий срок 90 с (`W/siteAuditWorkflowCrawl.ts:L41-43`).
- **Параллельность и 429:** окно 1-2 страницы, 8 МБ в полете; вдвое меньше при трети проблемных страниц (ошибка, блок, 429, ответ 10 с и дольше); рост +5 только при чистой выборке от 25 страниц, при max=2 не работает (`crawl-window.ts:L239-323`). Пауза не меньше 1 с между стартами, на свежий 429 удваивается до 10 с и остается; 429 ставит на паузу весь обход (Retry-After или 30, 60, 120 с), три отказавших URL подряд без отданной страницы или больше 2 часов ожидания останавливают обход (`crawl-throttle.ts:L21-33,L110-135`). Таймаут 15 с, HTML до 2 МБ, переадресации вручную, каждый хоп отдельная страница (`W/site-audit-workflow-helpers.ts:L82-94,L159-174`).
- **Рендеринг JS** (`LA/rendered-page.ts`, `docs/maintainers/SITE_AUDIT_RENDERING.md`): сначала обычный запрос; рендер, если читаемый HTML 2xx или заглушка защиты (`site-audit-workflow-helpers.ts:L185-219`). Сначала Cloudflare Browser Run (`networkidle2`, 20 с, L72-107), при сбое или блоке Context.dev (waitForMs 1000, 30 с, L109-147); если конечный URL не равен запрошенному, ответ отвергается (L58-66). Цена: Cloudflare $0.09/час, попытка считается как 20 с, около $0.0005; Context $0.0009 за кредит (`SH/audit-rendering.ts:L19-25`).

### A7-A8. Разбор HTML
`page-analyzer.ts`: потоковый htmlparser2 без DOM (L1-12). Извлекает title (не из svg), description и robots без учета регистра (L170-185), canonical, hreflang, og:*, порядок h1-h6 (L282), img с alt (null, если атрибута нет, L248), ссылки с анкором до 200 знаков и nofollow (L195-213), флаг `ld+json` (L263), слова с сегментацией для китайского, японского, тайского (L91-108), видимый текст, JS-оболочку (L347). Canonical из заголовка Link: `W/site-audit-workflow-helpers.ts:L14-29`.

### A9. Перелинковка
- В хранилище на страницу один JSON со списком внутренних целей, без анкоров и nofollow (`scratchpad-sql.ts:L11-19`, `siteAuditWorkflowPersist.ts:L83-99`). **Число входящих ссылок нигде не считается и не показывается.**
- **Сирота** (`ORPHAN_PAGES_SQL`, `scratchpad-sql.ts:L124-142`): 2xx, класс ok, не стартовый URL, на нее не ссылается другая обойденная страница (self-ссылка не в счет) и на нее не указывает переадресация. Индексируемость не проверяется (noindex тоже может быть сиротой, по SQL). Считается, только если очередь исчерпана, нет excludePaths и pathPrefix, нет непрочитанных JS-оболочек, граф не обрезан бюджетом 500 МБ (`W/siteAuditWorkflowPhases.ts:L357-362`, `FA/AuditScratchpad.ts:L104,L272`).
- **Битые ссылки:** `json_each` соединяется с `page_mirror` по url, порядок зафиксирован `CROSS JOIN` против квадратичного сканирования (`scratchpad-sql.ts:L92-114`). Ссылки на переадресации не флагаются.
- **Глубина:** первая найденная (BFS по порядку очереди, приближенно), порог 5 (`page-reporters.ts:L114`); у страниц только из карты глубины нет.

### A10-A12. Дубли, canonical, структурированные данные
- **Дубли** (`multipage-checks.ts:L294-348`): точная строка title и description, sha256 видимого текста (`page-analyzer.ts:L327`). Нечеткого сравнения нет (сознательно, без O(n²), PM-документ раздел 3). Не входят: не 2xx, noindex, canonical на другой URL, непрочитанные JS-оболочки (`LA/issues/multipage.ts:L209-242`). В находке размер группы и до 3 других URL.
- **Canonical:** HTML и заголовок Link; разные = конфликт; не на себя = info. Цель canonical (жива, noindex, редирект) не проверяется; одиночная переадресация не флагается.
- **Структурированные данные, hreflang, OG:** только сбор и запись (`FA/repositories/AuditRepository.ts:L201-216`); потребитель один, MCP-скрейп страницы (`src/server/lib/context/scrape-page.ts:L163`).

### A13. Lighthouse (платный)
Эндпоинт DataForSEO `POST /v3/on_page/lighthouse/live/json`, 4 категории (`src/server/lib/dataforseo/lighthouse.ts:L18,L53-70`), $0.005 за вызов, mobile и desktop отдельно, резерв 20 проверок (`SH/audit-schedule.ts:L22-40`). Выборка (`LA/lighthouse.ts:L127-179`): стартовая + по одной на шаблон URL (числа, uuid, даты, слаг из 3+ частей = параметр, `url-utils.ts:L167-190`), не больше 10 страниц. Защита от повторной оплаты: шаг `retries: 0`, платные вызовы в отдельном шаге (`W/siteAuditWorkflowPhases.ts:L203-222`, `W/auditStepConfigs.ts:L39-42`). Из ответа: 4 оценки, LCP, CLS, INP, TTFB и провалившиеся аудиты с важностью (`src/server/lib/lighthouseStoredPayload.ts:L154-176`). Предположение: формат совпадает с PSI `lighthouseResult`.

### A14-A16. Безопасность, приоритизация, запуск
- SSRF: частные адреса и `.internal` закрыты, DNS через DoH только для стартового URL (`LA/url-policy.ts:L8-259`), каждый хоп переадресации перепроверяется. Web Bot Auth и учетные данные краулера (`LA/web-bot-auth.ts`, `SH/crawler-access.ts`); режим Shopify (`docs/maintainers/shopify-crawling.md`).
- **Приоритизация:** critical/warning/info; сортировка по важности, затем остальное, чтобы при обрезке отпадали info (`FA/repositories/auditResultsQueries.ts:L266-268`). На обзоре счетчики и средние оценки Lighthouse (`src/client/features/audit/results/Overview.tsx:L82`), общей оценки нет.
- **Тексты:** `title`, `explanation` (почему важно), `howToFix` (шаг), 1-3 предложения. Есть «запрос для ИИ-агента» по находке или аудиту (`src/client/features/audit/results/fixPrompt.ts:L17-90`).
- Запуск вручную или по расписанию (weekly, monthly, `SH/audit-schedule.ts:L6-8`); сравнения прогонов в коде нет. MCP-инструменты `run_site_audit`, `get_audit_issues`, `get_audit_pages` и др. (`src/server/mcp/tools/site-audit-tools.ts:L181-898`).

### A17-A18. IndexNow, стенд, навык
- IndexNow (`src/server/features/indexnow/services/IndexNowService.ts:L12-14`, `O:docs/maintainers/specs/0016-indexnow.md`): ключ 32 hex на проект, файл `/{key}.txt` проверяется перед отправкой, пачка до 10 000, порядок Bing, Yandex, Yep. Автоотправку по итогам аудита сознательно не делают.
- Стенд `tests/badseo`: каждая страница объявляет `expectedIssues`, harness гонит настоящие `crawlPage`, `runPageReporters`, `findDuplicates`, `findRedirectChainsAndLoops` и сверяет набор находок (`tests/badseo/scripts/run-audit.ts:L1-40`).
- Навык `.agents/skills/seo-audit/SKILL.md`: методика отчета (SERP, объемы), не технический аудит; идея: сначала доступ, индексация, переадресации.

---

## 2. Что есть в Echo AI

Решения (`docs/DECISIONS.md`): 59, 71 (бесплатный аудит, GEO), 96 (план оптимизации, #364 закрыт), 128 (IndexNow), 147 (калитка). Публичная форма аудита выключена (`AUDIT_API` не передается, `docs/SITE-INDEX-READINESS.md`).

- **E1 Проба** `E:echo_api/site_probe.py`: HTTPS, robots.txt, sitemap, noindex главной, ответ, движок, Метрика, GA4; SSRF-защита с закреплением IP (L227), `is_bot_wall` (L750).
- **E2 Реестр** `E:echo_api/audit_checks.py` (вес 1-10): `robots` 10 (L61), `https` 7 (L82), `sitemap` 6 (L107), `noindex` 10 (L123), `metrika` 4, `response` 8 (L154; больше 2 переходов), `speed` 5 (L175; больше 3000 мс), `engine` 1; GEO: ИИ-роботы 9 (L223), текст главной (меньше 60 слов) 8 (L243), schema.org 7 (L261), структура h1+h2 5 (L280), контакты 4 (L299). 401/403/429 дают «нет данных» (L161).
- **E3 14 проверок страницы** `E:echo_api/audit_pages.py:L97-127`: статус 4xx/5xx, noindex, нет title, длина title 10-70, дубль title (без регистра, L142), нет description, длина 50-300, нет h1, несколько h1, нет canonical, alt, viewport, медленнее 3000 мс, меньше 100 слов; важность error/warning/info заведена на каждую.
- **E4 Оценки** (`audit_pages.py:L22-25,L207-248`): SEO = 100 минус штрафы (сайт: 14/7/2; страницы: 12/6/2, умноженное на `0.4+0.6*доля`, всего не больше 50); GEO = доля веса проверок «в порядке»; «нет данных» в оценку не входит, при меньше 3 проверок оценка не выдается. Важность по весу: 7+ error, 4-6 warning, ниже info (L28). Открытая часть отчета = треть самых заметных (`audit_checks.py:L343-348`).
- **E5 Обход** `E:echo_api/audit_crawl.py`: до 100 страниц, 512 КБ, таймаут 10 с, пауза 0,4 с и Crawl-delay (больше 10 с = только главная), бюджет 90 с, один запрос за раз (L28-47,L546). robots longest-match как у Google (L109-119), недоступный robots (5xx) = закрыт (RFC 9309, L541). Стоп на 403/429 (L589) и 5 ошибках подряд; `stop` и `partial`, остальное «нет данных». Нормализация: без utm, yclid, gclid, fbclid; больше 2 параметров или 7 уровней пути = не проверено (L334-364). Карта: до 1000 URL, 2 вложенных, без XML-парсера (L393-483). JS не рендерится.
- **E6 План оптимизации** `E:echo_api/site_plan.py` (#364): canonical_broken, canonical_other (L243), redirect_chain, internal_redirects (L269), sitemap_errors/noindex/redirects, not_in_sitemap (L288), broken_links, orphans, deep_pages (глубина больше 3 по BFS; сироты и глубина только при полном обходе, L329-378), lang_missing, jsonld_invalid, structured_org (L380), dup_host, dup_slash (до 4 запросов, `audit_crawl.py:L696`), speed_pagespeed, indexing_lag (L451). У пункта: что, где (до 20 адресов), почему, как исправить, кто исправит, источник и дата; сортировка priority, число страниц, id (L627); `coverage` показывает «в порядке» и «нет данных» с причиной.
- **E7** `site_index.py` (#624, открыт): индекс страниц для стратегии, карта до 1000 URL.
- **E8 Вебмастер** `E:echo_api/yandex_api.py`: `summary` (в поиске, исключено, L893), `in-search/samples` (L899), история показов и кликов, запросы, `diagnostics` только числа по важности (L1115-1141), отправка карты. Списка конкретных проблем, исключенных страниц с причинами, битых ссылок Вебмастера, переобхода в коде нет (поиск `links/internal/broken|recrawl|important-urls`).
- **E9 PSI:** источник `speed` в `site_health.py:L125-137` и потребитель `site_plan.py:L451`, проверка доступа `api/seo/integrations_check.py:L233`; сборщика, пишущего `speed`, в `app/echo_api` не нашел (поиск по `"speed"` и `pagespeedonline`); Issue #38 «не доставлено».
- **E10 IndexNow и калитка:** `indexnow.py`, `indexnow_service.py`, `docs/INDEXNOW.md` (только блоги на поддомене, `ECHO_INDEXNOW=1`, пачка до 1000), `index_gate.py` (доля в поиске меньше 60% среди 20 статей старше 14 дней = калитка закрыта).
- **Задачи:** открыты #962 (головная OpenSEO), #38, #31, #39, #355, #624, #638, #202; закрыты #364, #365. Открытых PR по аудиту нет.

---

## 3. Сравнение

### 3.1. По проверкам (статус 1-6)
| OpenSEO (порог) | Echo AI | Ст. |
|---|---|---|
| blocked-page, rate-limited-page | `response` 401/403/429 = «нет данных» (L161), обход стоп `limited`; метки на страницу нет | 3 |
| javascript-rendering-suspected | `geo_text_in_html` только главная, меньше 60 слов | 3 |
| crawl-* (4 типа) | `stop` + `partial` | 1 |
| server-error, broken-page, broken-internal-link, missing-title/-h1, multiple-h1, missing-meta, thin (150, у нас 100), title/description длины, noindex-page, orphan-page, deep-page (5, у нас 3), slow-response (1500, у нас 3000) | `page_status`, `broken_links`, `title_missing`, `h1_*`, `description_*`, `thin_content`, `title_length`, `page_noindex`, `orphans`, `deep_pages`, `page_slow`; длины у нас шире (10-70, 50-300) и одним типом | 1 |
| heading-order-skip | нет (парсер читает только h1/h2) | 5 |
| duplicate-title | `title_duplicate` (без регистра; canonical на чужой URL не исключается) | 3 |
| duplicate-meta-description | нет | 5 |
| duplicate-content (sha256) | нет; есть дубли адресов `dup_host`, `dup_slash` | 3 |
| images-missing-alt | `images_alt`, но alt="" считается пропуском (`audit_crawl.py:L209`): ложные срабатывания | 3 |
| canonical-conflict | заголовок Link не читается (`audit_crawl.py:L203`) | 5 |
| canonicalized-page | `canonical_other`, `canonical_broken` (цель недоступна или noindex) | 2 |
| redirect-chain | `redirect_chain`, `internal_redirects` | 2 |
| redirect-loop | нет находки: Fetcher дает ошибку `too_many_redirects` | 3 |
| no-outgoing-links | нет | 5 |

Есть только у нас: robots, HTTPS, sitemap, Метрика, движок, ИИ-роботы, schema.org и JSON-LD, контакты, viewport, lang, карта против обхода, дубли www и слеша, PSI, Вебмастер.

### 3.2. По возможностям
Данные РФ: «свой обход» = `audit_crawl`; ВМ = Яндекс Вебмастер; PSI = PageSpeed Insights.

| ID | Возможность | OpenSEO | Echo AI (Issue) | Статус | Данные РФ | Путь | Польза | Труд |
|---|---|---|---|---|---|---|---|---|
| A1 | Реестр проверок страницы | `audit-issues.ts:L21` | `audit_pages.py:L97`, `site_plan.py` | 3 | свой обход | 3 | высокая: меньше слепых зон плана | см. A1x |
| A1x | Дубли description и контента, пропуск заголовков, canonical-заголовок, нет ссылок | `multipage-checks.ts:L335`, `page-reporters.ts:L43,L99,L181` | нет | 5 | свой обход | 3 | средняя: дубли description частая ошибка сайтов услуг | S |
| A2 | Класс ответа blocked/429/error на страницу | `classify-fetch.ts:L370` | `is_bot_wall`, `stop=limited` | 3 | свой обход | 3 | средняя: «защита мешает», а не «сломано» | S |
| A3 | robots.txt | `discovery.ts:L123` | `audit_crawl.py:L69-137,L541` | 2 | свой обход | 1 | у нас лучше: Crawl-delay, RFC 9309, ИИ-боты | нет |
| A4-5 | Sitemap (вложенность, лимиты), порядок очереди | `discovery.ts:L359` | `audit_crawl.py:L423`, `webmaster_sitemap.py` | 3 | свой обход, ВМ | 3 | низкая: сайты малы, большие в #624 | M |
| A6 | Паузы, 429, остановка | `crawl-throttle.ts` | `PAUSE`, Crawl-delay, стоп (`audit_crawl.py:L31-47`) | 1 | свой обход | 1 | достаточно | нет |
| A7 | Признак JS-оболочки | `page-analyzer.ts:L347` | `geo_text_in_html` | 3 | свой обход | 3 | средняя: SPA-клиентам «текста нет в коде» (GEO) | S |
| A7r | Рендер JS | `rendered-page.ts` | нет | 6 | нет | нет | не подходит (раздел 5) | L |
| A9 | Битые ссылки, сироты, глубина | `scratchpad-sql.ts:L100-142` | `site_plan.py:L329` | 1 | свой обход | 1 | есть | нет |
| A9b | Число входящих ссылок, анкоры, куда вставить ссылки на новые статьи | нет (граф без анкоров, A9) | нет | 5 | свой обход, статьи Echo | 5 | высокая: статья без входящих ссылок остается сиротой | M |
| A10 | Дубли title, description, контента | `multipage-checks.ts:L294` | `title_duplicate`, `dup_host`, `dup_slash` | 3 | свой обход | 3 | средняя | S |
| A11 | Цепочки и циклы переадресаций | `multipage-checks.ts:L350` | `redirect_chain`, `internal_redirects` | 2 | свой обход | 1 | у нас лучше; цикл не флагается | S |
| A12 | Canonical, индексируемость | `page-reporters.ts:L92` | `site_plan.py:L243` | 2 | свой обход | 3 | у нас лучше (цель canonical проверяется) | S |
| A13 | hreflang | только сбор | нет | 6 | свой обход | нет | не подходит сейчас: клиенты на русском, проверок нет и у OpenSEO | M |
| A14 | Структурированные данные | только флаг | JSON-LD, типы, контакты (`audit_crawl.py:L263`) | 2 | свой обход | 1 | у нас лучше; валидация полей по типам (Article, FAQ, Product) ценна для GEO | M |
| A15 | Lighthouse и скорость | DataForSEO $0.005 | сбора PSI нет (#38, #31) | 4 | PSI бесплатно по ключу | 5 | высокая: LCP и скорость клиента в отчет | M |
| A15b | Провалившиеся аудиты Lighthouse с важностью | `lighthouseStoredPayload.ts:L154` | нет | 5 | PSI | 3 | средняя: «что именно тормозит» | M |
| A16 | Приоритизация, тексты | `audit-issues.ts`, `fixPrompt.ts` | веса, оценки, `fix_by`, coverage | 2 | свой обход | 1 | у нас лучше: кто исправит, что не проверено | нет |
| A16b | «Запрос для ИИ-агента» по находке | `fixPrompt.ts:L17-90` | в плане не нашел | 5 | свой обход | 3 | средняя: ускоряет правку разработчиком клиента | S |
| A17 | Честность неполного обхода | `CRAWL_STOP_ISSUE_TYPES` | `stop`, `partial`, `no_data` | 1 | свой обход | 1 | есть | нет |
| A18 | Исключаемые пути, подпапка | `audit-exclude-paths.ts` | нет | 5 | свой обход | 3 | низкая-средняя: закрытые разделы, блог в подпапке | S |
| A19 | Расписание и сравнение прогонов | расписание есть, сравнения нет | запуск не чаще 600 с (`site_plan_service.py:L41`) | 5 | свой обход, накопленные данные | 5 | высокая: «исправлено и новое» это результат услуги | M |
| A20 | IndexNow | `IndexNowService.ts` | `indexnow.py`, `indexnow_service.py` (#39) | 3 | IndexNow Яндекса | 1 | у нас блоги на поддомене; чужие сайты без доступа (решение 56) | S |
| A21 | Данные ВМ: проблемы, исключенные страницы | нет | только счетчики | 3 | ВМ | 5 | высокая: «почему страница не в поиске» от Яндекса | M |

Статусы по 24 строкам: 1 = 3, 2 = 5, 3 = 7, 4 = 1, 5 = 6, 6 = 2. Стенд `tests/badseo` (раздел 1, A17-A18) у нас без аналога: статус 5, труд M, польза средняя (регрессия проверок), путь 3.

### 3.3. Вебмастер для РФ
Предположение (по памяти о справочнике API v4, российские сайты не открывались; пути сверить с `docs/SEO-INTEGRATIONS.md`, как помечено в `yandex_api.py:L899-905`): у ВМ есть коды конкретных проблем `diagnostics` (мы берем число), события страниц в поиске с причинами исключения, история индексации, битые внутренние ссылки, очередь переобхода. Рекомендация: расширить `webmaster_diagnostics` до списка кодов (тексты свои), затем события страниц. Бесплатно, и это мнение Яндекса, которого свой обход не знает.

---

## 4. Алгоритмы к переносу

**4.1. Хеш содержимого (A1x, A10).** В `PageParser` копить видимый текст: из body, блочные теги дают пробел, script/style/noscript/svg пропускаются, затем `\s+` в один пробел и trim (`page-analyzer.ts:L161-168,L327-329`); хранить sha256, не текст. Группа: 2xx, не noindex, canonical пуст или равен себе, слов больше 0, размер 2+ (`multipage-checks.ts:L274-292,L343-346`). Находка хранит размер группы и до 3 других адресов (L323-328). Те же группы для description. S.

**4.2. canonical в заголовке Link (A12).** Разбить значение по запятой, регэксп `<url>;params`, искать `rel\s*=\s*"?canonical"?`, нормализовать с сохранением параметров (`site-audit-workflow-helpers.ts:L14-29`). Конфликт: оба заданы и не равны (`page-reporters.ts:L99-108`); эффективный canonical = HTML, иначе заголовок (L109). S.

**4.3. Порядок заголовков (A1x).** Собрать уровни h1-h6 по порядку; находка (info), если для какого-то i `order[i] > order[i-1]+1` (`page-reporters.ts:L43-48`). S.

**4.4. Цикл переадресаций (A11).** Хранить для каждого редиректа `url -> цель` (нужна цепочка из `response.chain`). Идти от голов (редиректы, на которые никто не указывает), копить хопы и множество seen; повтор = цикл, иначе 2+ хопа = цепочка, один issue на цепочку; затем обойти непосещенные редиректы (циклы без головы), один issue на цикл (`multipage-checks.ts:L350-426`). У нас Fetcher прерывается на `too_many_redirects`, нужно сохранить последнюю цель. S.

**4.5. Класс ответа (A2).** Порядок (`classify-fetch.ts:L370-394`): 0 = error; 429 = rate_limited (раньше защиты); cf-mitigated, 401, 403, 202 = blocked; 2xx с заглушкой в первых 4000 знаков тела (шаблоны L359-368) = blocked; 503 с маркерами = blocked; иначе ok. Blocked не считать битой ссылкой. S.

**4.6. JS-оболочка (A7).** Все условия сразу: корень приложения (`id` root, app, __next, __nuxt или `app-root`) вне head и script; исполняемый script; меньше 20 слов; нет заголовков, ссылок, картинок (`page-analyzer.ts:L38-39,L224-226,L256-262,L347-353`). Тогда не выдавать тонкий контент и отсутствие h1, исключить из дублей и сирот, написать «содержимое может требовать JavaScript» (`multipage.ts:L209-223`). S.

**4.7. Важность аудитов Lighthouse (A15b).** Для аудитов со `scoreDisplayMode` не numeric/notApplicable/informative/manual/error и оценкой меньше 90: critical при потере 300 мс и больше, или 150 000 байт и больше, или оценке меньше 50; warning при 100 мс, 50 000 байт или оценке меньше 90; иначе info (`lighthouseStoredPayload.ts:L154-176,L196-209`). Страницы: стартовая + по одной на шаблон URL (`lighthouse.ts:L127-179`), для нас 5-7. Источник PSI `runPagespeed`, ошибка и 429 не превращаются в ноль (#38). M.

**4.8. Исключаемые пути (A18).** Шаблон начинается с `/` или `*`, до 20 по 200 знаков; сопоставление с путем и запросом с начала, `*` любая последовательность, `$` конец (`audit-exclude-paths.ts:L1-30`); исключенные URL не входят в очередь и лимит, сирот при исключениях не считать (`siteAuditWorkflowPhases.ts:L357-362`). У нас готов `_match` (`audit_crawl.py:L140-163`). S.

**4.9. Входящие ссылки и перелинковка статей (A9b, рекомендация, своя разработка).** `site.inbound` уже строится (`site_plan.py:L226-232`): считать `len(inbound)` на страницу, хранить анкоры до 200 знаков, для новой статьи предлагать 2-3 страницы сайта с подходящей темой (title и h1 из индекса #624) и высокой входящей массой. Нигде не реализовано. M.

**4.10. Условия против ложных срабатываний (перенять).** Сирот не считать при неполном обходе, исключениях, подпапке, JS-оболочках (`siteAuditWorkflowPhases.ts:L357-362`); защиту не считать битой ссылкой; noindex и canonicalized не брать в дубли.

---

## 5. Не подходит

- **Рендер JS (Cloudflare, Context.dev).** Платные внешние сервисы, на сервере Beget нет headless-браузера, решение 49. Замена: 4.6 и «нет данных».
- **Lighthouse через DataForSEO.** Платный поставщик, только по согласию владельца; замена PSI.
- **10 000 страниц, Durable Object, Workflows, R2.** Не наша архитектура (один сервер, Python, PostgreSQL); клиентам хватает 100-300 страниц, больше в #624.
- **Web Bot Auth, учетные данные краулера, режим Shopify.** Мы услуга под ключ: владелец сам дает доступ. Вернуться, если защита станет частой причиной «нет данных».
- **hreflang сейчас.** Проверок нет даже у OpenSEO, клиенты на русском.
- **Автоотправка IndexNow по итогам аудита.** OpenSEO сам отказался; у чужих сайтов нет доступа к корню (решение 56).
- **Текст навыка seo-audit.** Методика под платные данные; только идея приоритета.

---

## 6. Неизвестно / не проверил

- Точный список методов Вебмастера и права токена клиента (российские сайты не открывались); раздел 3.3 по памяти.
- Хранит ли Echo историю планов и сравнивает ли прогоны: в `site_plan_service.py` поиск `previous|diff|history` пуст.
- Читает ли наш `Fetcher` Retry-After при 429 (`site_probe.py:L308-455` не читал).
- Квоты PSI на 1/10/50/100/1000 клиентов не считал.
- «Сирота включает noindex» выведено чтением SQL (`scratchpad-sql.ts:L124-142`), тестом не подтверждено; число тестов оценочное.

**Платное:** у OpenSEO Lighthouse (DataForSEO $0.005 за вызов, до 20 на аудит) и рендер JS (Cloudflare около $0.0005 за попытку, Context $0.0009 за кредит). Для переносов в Echo AI не нужно: свой обход, PSI, Вебмастер, IndexNow.
