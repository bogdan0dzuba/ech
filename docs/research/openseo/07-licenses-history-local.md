# 07. Лицензии, история, локальное продвижение, прочее (префикс L)

Источники: OpenSEO `/home/user/ext/open-seo` коммит 90ec204e (v0.1.36), Echo AI `/home/user/ech` main a408532.
Сокращения ссылок: **OS** = https://github.com/every-app/open-seo/blob/90ec204eea64ac7ee6347f01ddd50f3c8edbd246/ ; **E** = https://github.com/bogdan0dzuba/ech/blob/a408532/ .
Метки: ФАКТ (в коде/файле), ПРЕДПОЛОЖЕНИЕ, РЕКОМЕНДАЦИЯ. Лицензии пакетов получены командой `npm view <pkg> license` (сеть к registry.npmjs.org работала); это лицензия последней опубликованной версии, а не обязательно версии из pnpm-lock.

---
## 1. Лицензии

### L1. Лицензия проекта и вложенных файлов
- ФАКТ: `OS LICENSE` (стр. 1-21): MIT, уведомление **«Copyright (c) 2026 Ben Senescu»**, далее стандартный текст MIT («The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software»). Единственный корневой LICENSE. Поля `license` в корневом `package.json` нет; в `plugins/openseo/.claude-plugin/plugin.json`, `.cursor-plugin`, `.codex-plugin` указано `"license": "MIT"`.
- ФАКТ: `OS .agents/skills/deslop/LICENSE`: MIT, **«Copyright (c) 2026 Stephen D. Turner»** (1074 байта). Это чужой навык, скопированный в репозиторий; при переносе текста навыка deslop нужно сохранить именно это уведомление. Других LICENSE в репозитории нет (`find -iname 'LICENSE*'` дал два файла).
- ФАКТ: `OS retroactive-contributions.md`: два внешних вкладчика (@roozjalali PR 424, @dschoon PR 459) вошли в релиз v0.1.16 без авторства в коммите. Отдельного CLA/CONTRIBUTING-соглашения о передаче прав я не искал (см. раздел 6).
- ФАКТ: в `web/package.json` поля license нет; сайт `web/` лежит в том же репозитории и под тем же корневым MIT (предположение: отдельной лицензии для сайта нет, исключений в LICENSE не записано).
- ФАКТ: название и логотип «OpenSEO» нигде не оговорены как товарный знак (grep по README/LICENSE `trademark|brand` пуст). РЕКОМЕНДАЦИЯ: MIT не дает права на имя; в Echo AI не использовать название и логотип OpenSEO и не писать «powered by OpenSEO» в клиентском интерфейсе.
- Каталог `.oss-scanner` (ФАКТ): `Dockerfile` (образ node:22 для сканера Anthropic OSS Scanner, CI=true, pnpm 10.30.1, код копируется в /src) и `threat_model.md` (описание продукта, режимов `AUTH_MODE` hosted / local_noauth / cloudflare_access, карта кода). Это служебные файлы проверки безопасности, не лицензия и не зависимость; для Echo полезен только как образец модели угроз.

### L2. Зависимости (рантайм, из package.json), нестандартное выделено
Проверено 60+ пакетов. Все MIT, ISC, BSD, Apache-2.0, кроме перечисленных:

| Пакет | Лицензия | Комментарий |
|---|---|---|
| **react-leaflet 5.0.0** (и @react-leaflet/core) | **Hippocratic-2.1** | единственная нестандартная лицензия среди прямых зависимостей. Это «этическая» лицензия (запрет использования для нарушения прав человека), не одобрена OSI, юридически не равна MIT. Используется в UI карт: `OS src/client/features/local-seo/LocalRankMap.tsx`, `LocalCenterMap.tsx`, `LocalListingMap.tsx`, `GoogleMapsTiles.tsx`, `src/report-widgets/rank-grid.ts` |
| postgres (porsager) | Unlicense | общественное достояние, ограничений нет |
| disposable-email-domains-js | CC0-1.0 | список одноразовых почтовых доменов (данные), без ограничений |
| leaflet | BSD-2-Clause | сохранять уведомление при распространении |
| posthog-js | Apache-2.0 AND MIT | аналитика, нам не нужна |
| takumi-js | MIT OR Apache-2.0 | генерация картинок |
| cf, wrangler | MIT OR Apache-2.0 | |
| Apache-2.0 (стандартные, но с условиями NOTICE/изменений) | @modelcontextprotocol/client, server; @openrouter/ai-sdk-provider; ai (Vercel AI SDK); class-variance-authority; drizzle-orm; http-message-sig; web-bot-auth; alchemy; portless; typescript; @playwright/test | |
| ISC | yaml, knip | |

AGPL/GPL/SSPL/BUSL/Commons Clause: среди проверенных пакетов **не найдено**. Не проверены транзитивные зависимости (в `pnpm-lock.yaml` около 1500 записей, лицензий в lock-файле нет, `node_modules` отсутствует): см. раздел 6.

### L3. Что можно переносить в Echo AI (Python) и какие уведомления сохранять
- ФАКТ/РЕКОМЕНДАЦИЯ: код OpenSEO под MIT, перенос и адаптация разрешены, в том числе коммерческие. Условие одно: сохранить уведомление «Copyright (c) 2026 Ben Senescu» и текст разрешения MIT в копиях «существенных частей». Для портирования алгоритма на Python (переписанная логика, не копия текста) строгой обязанности нет, но безопасная практика: при прямом переносе кода или тестов добавить файл **`THIRD_PARTY_NOTICES.md`** в корень репозитория Echo с блоком:
  - «Portions derived from OpenSEO (https://github.com/every-app/open-seo), commit 90ec204, MIT License, Copyright (c) 2026 Ben Senescu» + полный текст MIT;
  - при переносе навыка deslop: отдельный блок «Copyright (c) 2026 Stephen D. Turner», MIT;
  - в комментарии модуля-потомка ссылка `# Алгоритм по OpenSEO src/shared/local-seo.ts (MIT)`.
- В репозитории Echo файла LICENSE нет (`ls /home/user/ech/LICENSE*` пусто); добавлять MIT-уведомление нужно только в THIRD_PARTY_NOTICES.md, лицензировать сам Echo это не заставляет.
- Библиотеки для Python/React Echo: брать только то, что подтверждено в licenses выше; **не тащить react-leaflet** (Hippocratic), а использовать чистый `leaflet` (BSD-2) или MapLibre GL JS (BSD-3, не проверено npm view, ПРЕДПОЛОЖЕНИЕ) либо Яндекс Карты JS API по их условиям (ограничение, см. L5).
- Ограничения по данным и внешним условиям, не по лицензии кода:
  1. Карта Google (`OS src/server/features/local-seo/services/GoogleMapsService.ts`, Map Tiles API) требует свой ключ и биллинг Google; в коде тайлы не сохраняются у себя (`Cache-Control: private`, строки комментария «without creating a shared CDN cache or storing imagery ourselves»), показывается copyright из `/tile/v1/viewport`. Для РФ не годится как основа (см. L5); при переносе в Echo не копировать.
  2. DataForSEO: данные платные и ограничены условиями поставщика; «Данные в РФ без DataForSEO» ниже.
  3. Hosted-часть OpenSEO (Autumn, PostHog, Loops, Dub, Meta Conversions) не переносится: это внешние сервисы со своими условиями.
  4. Тексты навыков (`.agents/skills/*/SKILL.md`) под MIT, но по правилам Echo (docs/CONTENT-QUALITY.md) переносить их как данные/образцы, не как инструкции.

---
## 2. История и незавершенное

### L4. Темп и направления (ФАКТ, `git log`)
- Первый коммит 2026-02-27, последний 2026-12-15, 1300 коммитов (вместе с автоматическими «release»). По месяцам: фев 14, мар 56, апр 83, май 82, июн 79, июл 104, авг 102, сен 162, окт 246, ноя 251, дек (до 15-го) 121. Ускорение примерно x3 с сентября.
- С 2026-10-15 по 2026-12-15: 495 коммитов, авторы Carter Smith 276, Ben Senescu 211, posthog[bot] 9; 23 коммита-релиза. Около 53 коммитов про биллинг/кредиты/планы, 17 про local/maps.
- Крупные направления за 2 месяца по темам коммитов (ФАКТ): 
  1. Перепроектирование приложения и дизайн-система «Optic», «graphite tree» (релиз v0.1.33 «Redesigned every page»).
  2. Ранг-трекинг: лимиты 2500/5000 ключей на трекер (PR 1313, 1318), «читать каждый ключ минимум три раза, чтобы обойти отравленную выдачу Google» (PR 1195), страны трекера, регистр для турецкого (PR 1145).
  3. Site audit: подпапка как область обхода (PR 1463), исключение путей (PR 1307), аудит тела страниц свыше 1 МБ (PR 1423), распознавание страниц «Checking your browser» (PR 1334), расписание weekly/monthly (PR 1587, 1586), память 10 000 страниц (PR 1234), Shopify (PR 1361).
  4. AI visibility: Google AI Mode в отслеживании (PR 1285), до 300 промптов на проект (PR 1310), библиотека AEO playbook (PR 1496), автовыбор последних моделей (PR 1506), доступ к сохраненным результатам без ключа OpenRouter (PR 1215), исправление AI Overviews: засчитываются цитируемые сайты, а не google.com (релиз v0.1.36).
  5. Keywords: подсказки по темам сайта и Search Console (PR 1212), импорт списка (PR 1147), поиск с `*` (PR 1205), не менять регистр найденных ключей (PR 1333), «Count only organic rankings» (PR 1427), общие фильтры (PR 1591), ускорение выдачи и кеша (PR 1594).
  6. Local SEO: «Track a business's Google Maps rankings across a local grid» (PR 1021) и расписание проверок (релиз v0.1.36).

### L5. Незавершенное
- TODO/FIXME: по `src`, `web/src`, `scripts`, `deploy` строки TODO/FIXME практически отсутствуют (совпадения только в `src/worker-configuration.d.ts` (генерируемый файл) и в `src/client/features/dashboard/dashboardSteps.ts`, `DashboardOnboarding.tsx` как слово из предметной области). ФАКТ: долг фиксируется не TODO, а разделами «Future directions (not built)» в спецификациях.
- Feature flags (`OS src/server/lib/featureFlags.ts` стр. 10-24, 31-34): `PauseScheduledRankChecks`, `PauseScheduledLocalChecks`, `PauseScheduledSiteAudits` (аварийные выключатели при простое DataForSEO), `ChatGptSignIn` (пока OpenAI не одобрила приложение; комментарий «Delete the flag once the button is on for good»), `SeoWrapped` (страницы выключены, пока флаг не включен); числовой `CloroSerpTrafficPercent` (процент SERP-запросов в cloro.dev вместо DataForSEO, по умолчанию 0). Только hosted-production привязывает Flagship, у self-host все флаги выключены. ИДЕЯ для Echo: аварийные выключатели платного поставщика соответствуют нашим ECHO_* (Issue 636, PR 714).
- Спецификации: каталог `docs/maintainers/specs/` (после коммита 37b5bdba «Flatten the repository root» путь `specs/` содержит только `0015-billing-lifecycle-emails.md`; на корневой `specs/0008...` ссылаются устаревшие пути). Всего 24 файла (0001-0023, номер 0017 использован дважды). Статусы по тексту: «Proposed (June 2026), pending technical design» только у `0005-onboarding-agent.md` (с пометкой, что сделано иначе: чат, а хранение стратегии отложено; позже реализовано как project-context в `src/server/features/project-context`, ПРЕДПОЛОЖЕНИЕ по наличию каталога). Остальные «Accepted». Spec 0008 (локальные локации) содержит «Future directions (not built)»: приоритетная сортировка городов (GeoNames/Census), быстрый путь по ZIP, мульти-городской fan-out, серверная валидация `location_name`. Spec 0009 и 0004 частично заменены более поздними решениями (0004: «Superseded in part (September 2026)»).
- Открытые Issues OpenSEO: запрос `https://api.github.com/repos/every-app/open-seo/issues?state=open&per_page=100` **отклонен** средой («GitHub access to this repository is not enabled for this session»). Данных об Issues нет.

---
## 3. Локальное продвижение

### 3.1 Что есть в OpenSEO

**L6. Сетка рангов Google Maps (local rank grid)**
- Файлы: `OS src/shared/local-seo.ts` (формулы), `src/server/features/local-seo/services/localSeoCollection.ts`, `LocalSeoService.ts`, `scheduledLocalChecks.ts`, `src/server/workflows/LocalRankWorkflow.ts`, UI `src/client/features/local-seo/*` (около 20 компонентов), БД `src/db/local-seo.schema.ts` и `src/db/pg/local-seo.schema.ts`, MCP `src/server/mcp/tools/local-seo-tools.ts` (1157 стр.), `get-local-rank-tracker.ts`.
- Вход: бизнес (title, cid, placeId, координаты), до 20 ключей (`MAX_LOCAL_KEYWORDS`, `OS src/types/schemas/local-seo.ts` стр. 37), сетка 3x3 или 5x5 (`localGridSizeSchema`, стр. 46), шаг 0,25-10 км (стр. 48), язык, расписание daily/weekly/monthly/manual.
- Алгоритм сетки (ФАКТ, `OS src/shared/local-seo.ts` стр. 122-145): `latStep = spacingKm / 110.574`; `lngStep = spacingKm / (111.32 * max(|cos(lat)|, 0.01))`; точка (row, col) = центр + `(middle - row) * latStep`, `(col - middle) * lngStep`, `middle = (N-1)/2`, строка 0 это север, порядок row-major, округление 7 знаков.
- Масштаб (стр. 98-106): `zoom = min(18, max(4, floor(log2(24045 * cos(lat) / spacingKm))))`. Обоснование в комментарии: без явного zoom DataForSEO выбирает его для каждой точки сам и ранги несравнимы; фиксированный zoom 14 уводит бизнес за границу вьюпорта при шаге 2-3 км.
- Запрос на точку (ФАКТ, `localSeoCollection.ts` стр. 87-100): `locationCoordinate = "lat,lng,{zoom}z"`, `searchType: maps`, `device: mobile`, `depth: 20` (`LOCAL_RANK_DEPTH`), `searchPlaces: false`.
- Определение «своей» позиции (стр. 310-360): строка результата сопоставляется по `cid` или `place_id` бизнеса; ранг = `rank_absolute ?? rank_group ?? индекс+1`; дубли убираются по идентичности (`cid:`, `place:` или `point:id:rank`); сохраняются все бизнесы точки (название, адрес, рейтинг, число отзывов, ранг) - из них строится «кто первый в каждой точке».
- Подписи точки (`localPointLabel`, стр. 168): `#N`; «Not in returned top 20» при 20+ результатах без своего; иначе «Not found · N listings returned»; Pending; «Search failed».
- Источник данных и цены (ФАКТ): DataForSEO SERP Google Maps. Живой запрос `LOCAL_SERP_LIVE_USD = 0.002` (`OS src/shared/local-seo.ts` стр. 38), очередь standard `0.0006` на задачу (стр. 41), high priority `0.0012` (`OS src/server/lib/dataforseo/pricing.ts` стр. 155). Стоимость ручной проверки = `ключи * N^2 * 0.002` USD (3x3 и 5 ключей = 45 запросов = 0,09 USD сырой). Расписание использует очередь пачками по `MAX_TASKS_PER_POST`.
- Защита от повторных платных вызовов (ФАКТ): шаг Workflow `ONCE` с `retries.limit: 0` для платных поисков (`LocalRankWorkflow.ts` стр. 41), сбой шага помечает точки как failed, а не покупает заново; `task_post` без записи в БД, чтобы сбой БД не потерял оплаченные task id; чтение `task_get` бесплатно и повторяемо; жесткое подтверждение цены `maxCostCredits` (`LocalSeoService.ts` стр. ~161: «The check estimate changed. Review the new cost»); блок параллельного запуска и признание зависшего прогона (`STUCK_RUN_AFTER_MS`); кредитный холд, при нехватке точки помечаются «Not enough credits» и пропуск `insufficient_credits`.
- Расписание (`scheduledLocalChecks.ts`): бюджет `SCHEDULED_LOCAL_SEARCH_BUDGET = 500` поисков за тик cron (стр. 44), платный план обязателен (`plan_required`), пропуск `no_keywords`, аварийный флаг `PauseScheduledLocalChecks`. Опрос очереди 14 раундов (2,2,3,3 минуты и далее по 4, итого около 50 минут, `LocalRankWorkflow.ts` стр. 56-71), порции по 16 задач, волна из 6 параллельных запросов (лимит 6 исходящих соединений Worker).
- Поиск своей карточки (`LocalSeoService.ts` стр. 81-120): живой Maps-поиск «название бизнеса в городе» (`depth 20`, desktop), сопоставление, стартовые ключи `starterKeywords` (стр. 70): до 5 штук = верхние ключи ранг-трекинга проекта + основная категория Google + «категория near me».
- Дополнительные данные Business Data (`OS src/server/lib/dataforseo/business.ts`): `/v3/business_data/business_listings/search/live` (листинги по координате и категориям, фильтры рейтинга/отзывов/claimed; цена `0.012 + 0.00036 * limit`, `pricing.ts` стр. 101-102), `google/my_business_info/live` (0.0054), `google/reviews` и `extended_reviews` (очередь, `task_post`/`task_get`), `questions_and_answers`, `my_business_updates`, `business_listings/categories`. MCP-инструменты: `search_local_businesses`, `get_local_serp_results`, `get_business_profile`, `get_business_reviews`, `get_local_rank_grid`, `get_google_business_questions`, `get_business_updates`, `list_business_categories`.
- Локальные объемы (`OS src/server/features/keywords/services/research/local-volume.ts`, 77 стр.) и spec 0008 (`OS docs/maintainers/specs/0008-local-rank-tracking-locations.md`): `location_name` вроде `Enid,Oklahoma,United States` из реестра DataForSEO `/v3/serp/google/locations/{iso}` (9,5 МБ / 60k записей для США, слим-версия 23k / 1,5 МБ, KV 30 дней); объем/CPC из Google Ads `search_volume` по городу, KD и intent страновые; пример «rv storage near me» 135K национально и 70 в Питтсбурге.
- Карта-подложка: `GoogleMapsService.ts` (стр. 47-80) создает сессию Google Map Tiles API (`/v1/createSession`, roadmap, en-US/US), кеш сессии в памяти с запасом 60 с, тайлы через авторизованный маршрут `src/routes/api/local-seo/maps/$projectId/$z/$x/$y.ts`; ключ `GOOGLE_MAPS_API_KEY` описан в `OS docs/GOOGLE_MAPS_SETUP.md` (включить биллинг, ограничить ключ API Map Tiles, дневная квота).

### 3.2 Что есть в Echo AI (ФАКТ, поиск по коду и Issues)
- `grep` по `app`, `docs`, `site`, `web/src` по «Яндекс Бизнес», «Яндекс Карты», «2ГИС» находит только `docs/research/wordstat-2026-12-09/phrases.csv` и `raw.json` (данные Вордстата), кода и решений нет.
- Issues: поиск «локальн» (issue и pr) пуст; «Яндекс Бизнес» дает только #37 (Вордстат), #181, #137 (общие); «карты 2ГИС» дает PR #268 (open) «Справочник: 22 события соцсетей, видео и карт, два руководства (Refs #238)» (это цели Метрики, не локальное SEO). **В работе по локальному продвижению ничего нет.**
- Регион уже присутствует в панели ИИ-вопросов: `E app/echo_api/ai_panel.py` (вопросы из полей брифа «услуги, регионы», стр. 7, 249-270), `ai_providers.py` стр. 59 (регион и язык панели). Это не позиции в картах.

### 3.3 Для РФ: данные без платного поставщика (РЕКОМЕНДАЦИЯ, не проверено запросами)
- Организации в Яндекс Картах и 2ГИС: официальных открытых API для чужих позиций нет; автоматизация браузером российских сайтов запрещена правилами проекта (CLAUDE.md, решение 56). Вывод: позиции в Яндекс Картах и 2ГИС «нет данных» без платного поставщика или ручного замера клиентом.
- Что доступно без платных: Яндекс Вебмастер (регион сайта, региональные запросы), Яндекс Метрика (география, цели «маршрут», «звонок»), Вордстат (региональные частоты по городам, уже собран `docs/research/wordstat-2026-12-09`), Yandex Search API (выдача под регион, если включен), Search Console (страна/устройство, без города), PageSpeed. Сетка рангов как таковая в РФ без платного поставщика не воспроизводится; позиции в органике по региону можно получать через Yandex Search API с параметром региона (ПРЕДПОЛОЖЕНИЕ, нужна проверка тарифа и условий).
- Своя практика: чек-лист карточки (категории, часы, фото, ответы на отзывы) можно перенести как инструкцию клиенту, а данные собрать из брифа клиента («факты только из брифа»).

---
## 4. Прочее

**L7. IndexNow**
- OpenSEO ФАКТ: `OS src/server/features/indexnow/services/IndexNowService.ts` стр. 11-16: эндпоинты по порядку Bing `https://www.bing.com/indexnow`, Yandex `https://yandex.com/indexnow`, Yep; таймаут 10 с; до 10 000 URL (`src/types/schemas/indexnow.ts` стр. 7); ключ 32 hex, создается один раз на проект, гонка первой записи решена перечтением (стр. 61); перед отправкой проверка файла-ключа `https://{host}/{key}.txt` (стр. 79): 404/410 = нет файла, редирект = ошибка, содержимое должно равняться ключу; Bot-защита и таймаут не блокируют отправку; при 429/5xx/таймауте следующая площадка, при отказе ключа сразу ошибка; 202 = ключ еще проверяется. Группировка по хосту, URL чужих доменов пропускаются. Бесплатно. MCP `submit_indexnow_urls`, UI `src/client/features/settings/IndexNowSettings.tsx`. Описание: `OS docs/maintainers/specs/0016-indexnow.md`. Тест `IndexNowService.test.ts`.
- Echo ФАКТ: `E app/echo_api/indexnow.py` (133 стр., `ENDPOINT = https://yandex.com/indexnow`, `MAX_BATCH = 1000`, `SiteKey.generate` 32 hex, `key_file()`), `indexnow_service.py` (289 стр.); PR #330 и #543 закрыты (блоги на поддомене, решение 128, миграция 0046); Issue #39 открыт; #31 (проверка источников с Beget).
- Статус: **2 у нас лучше** в части интеграции с публикацией по событию; перенять из OpenSEO только предпроверку файла-ключа на точном хосте без редиректов и запасные площадки, если еще нет (S, проверить `indexnow_service.py`).

**L8. Embed-ссылки** (`OS docs/maintainers/specs/0022-embed-links.md`)
- ФАКТ: `/e/<token>`, `/e/<token>/<widget>`, `/e/<token>/data`; один токен на проект (таблица `project_embeds`); read-only, любые frame-ancestors, вызов MCP-инструмента от имени создателя ссылки с подменой projectId, лимит запросов на токен; отзыв = удаление строки; код `src/server/features/embeds/*`. Не подходит в таком виде для Echo: клиент не самообслуживание; но идея «живой публичный отчет по токену» перекликается с отчетом клиенту, ссылкой по ключу 256 бит (`E app/echo_api/audit_routes.py` стр. 1-6).

**L9. SEO Wrapped** (`OS src/server/features/wrapped/*`, `src/shared/seo-wrapped.ts`)
- ФАКТ: колода итогов по Search Console. Период (`wrappedPerformance.ts` стр. 41): от дня установки; меньше 28 дней = режим New; иначе окно не длиннее 240 дней (два окна в 16 месяцев GSC), сравнение с предыдущим периодом такой же длины; `GSC_DATA_LAG_DAYS`. «Победа» (стр. 237-260): рост минимум на 10% и на реальную величину: кликов не менее +10, показов не менее +100 (иначе 3 клика в 4 не победа); типы побед Clicks, Impressions, Top10, Climbers (до 5 растущих запросов). Кеш колоды `DECK_CACHE_VERSION = "v1"` (`WrappedService.ts` стр. 258). За флагом `SeoWrapped`.
- Польза для Echo: пороги «победы» хорошая защита от шума, подходят к принципу честности (не обещать рост). Вариант для отчета клиенту, источник Метрика/Вебмастер (S-M, адаптация).

**L10. Проекты и организации** (`OS docs/maintainers/specs/0011-multi-user-organizations.md`, `src/server/features/projects/*`)
- ФАКТ: роли owner/admin/member (Better Auth): `billing:manage` только owner; `project:create/delete/accessAll` и `integration:manage` owner и admin; member видит только выбранные проекты; приглашать можно admin или member, не owner; роли читаются из строки участника на каждый запрос, не из токена. Hosted only.
- Echo ФАКТ: `E app/echo_api/projects.py` (158 стр.): проект = клиент, `membership` многие-ко-многим (owner/member), `MAX_OWNED = 10`, выбор проекта заголовком `X-Echo-Project` и cookie `echo_project`; Issue #436, решение 107. **1 есть у нас**.

**L11. Onboarding** (`OS docs/maintainers/specs/0005..0006`, `src/client/features/dashboard/DashboardOnboarding.tsx`, `dashboardSteps.ts`, `websiteResearch.ts`)
- ФАКТ: онбординг-чат: агент читает сайт (`read_website`), берет метрики и пишет стратегию; позже «ведущий онбординг через ChatGPT и Claude» (PR 1607). Автогенерация подсказок ключей из темы сайта и Search Console (PR 1212). Echo имеет ход работы клиента из 13 шагов (`docs/ADMIN.md`, решение 950, `client_progress.py`) и дорожную карту автоподключения (Issue #493). **1 есть у нас**, модельного агента на этапе 1 нет по правилам (сервер не вызывает API моделей).

**L12. Free tools** (`OS web/src/lib/free-tools/*`)
- ФАКТ: 7 инструментов (backlink-checker, competitor-keyword-finder, keyword-generator, website-traffic-checker, competitor-analysis, spam-score-checker, seo-report); защита: Cloudflare Turnstile (`turnstile.ts`), счетчик в Durable Object на каждые UTC-сутки (`budget.ts`, атомарное резервирование до обращения к поставщику, включая неудачные попытки, сбой на границе суток), потолки в `spend.ts`: `PER_IP_CALLS_PER_DAY = 40`, `ALL_TOOLS_CALLS_PER_DAY = 6000` платных вызовов DataForSEO в сутки, `SEO_REPORTS_PER_DAY = 25`; ограничения вынесены из маркетингового реестра в отдельный файл, чтобы правка текста не меняла потолок (комментарий стр. 5-6 `tool-pages.ts`). Описание: `OS docs/maintainers/FREE_TOOLS_PROTECTION.md`.
- Echo: бесплатный аудит `E app/echo_api/audit_*.py` (лимиты по посетителю, по сайту, общий потолок, ключ отчета 256 бит), платных вызовов нет. **2 у нас лучше** по безопасности (нет платной зависимости), **3** по набору инструментов: ценность для РФ имеют только проверки без платных данных.

**L13. Бесплатный SEO-отчет** (`OS docs/maintainers/free-seo-report.md`, `OS web/src/lib/seo-report/*`, около 4000 строк)
- ФАКТ: форма (сайт + email + страна + Turnstile), API `GET/POST /api/seo-report` (GET: `{open}`; POST: `site`, `email`, `locationCode`, `turnstileToken`), партнерские origins, письмо со ссылкой на PDF (`pdf.ts`, 828 стр.), отчета-страницы нет. Лимиты `limits.ts`: 1 отчет на ящик в сутки (стр. 7), 100 писем в сутки, 3 одновременно, очередь 25, ожидание не более 26 часов, 20 желающих на сайт, повторная выдача отчета до 30 дней, ссылка живет 90 дней, до 12 страниц сайта, до 30 вызовов модели, 500 000 токенов, 15 минут. Бюджет модели `SEO_REPORT_MODEL_USD = 1` на отчет (`spend.ts` стр. 27) с учетом цен моделей по таблице (`SEO_REPORT_MODEL_PRICES`), остановка без отчета, если следующий вызов может превысить. Данные: 5 запросов DataForSEO (ключи домена 100, ключевые из семян 150, SERP 20 строк; `research.ts`). План отчета (`plan.ts` стр. 9): максимум 3 хода (`MAX_MOVES`) с полями action, page, keyword, searches, difficulty, holders, steps, why. Навык `customer-keywords.md`. Список «удаленных сайтов» `removed-sites.json`.
- Echo ФАКТ: бесплатный аудит (Issue #200 закрыт, #201, #202, #203 открыты: ИИ-видимость, PDF и заявки, связь с кабинетом), PDF `audit_pdf.py` (110 стр.), заявки `audit_leads.py` (391 стр.), хранение `audit_retention.py`. Что стоит взять из OpenSEO: потолок расходов на одну единицу работы и «остановка без результата» вместо превышения (`spend.ts`), повторная выдача свежего отчета вместо повторной генерации (`reuseDays: 30`), отзыв сайта по списку «удалить из отчетов». **3 частично, можно улучшить**.

---
## 5. Таблица сравнения

| ID | Возможность | OpenSEO (ссылка) | Echo AI (ссылка, Issue) | Статус | Данные в РФ без DataForSEO | Путь | Польза | Труд. |
|---|---|---|---|---|---|---|---|---|
| L1 | Лицензия MIT и THIRD_PARTY | `OS LICENSE#L1` | нет LICENSE у Echo | 5 нет и ценно | не применимо | 5 свой файл THIRD_PARTY_NOTICES.md | средняя: защита при переносе кода | S |
| L2 | Аудит лицензий зависимостей (react-leaflet Hippocratic) | `OS package.json` | не проверялось | 5 нет и ценно | не применимо | 1 свой чек-лист | средняя: не занести нестандартную лицензию | S |
| L6 | Сетка рангов Google Maps (формулы сетки, zoom, холд, очередь) | `OS src/shared/local-seo.ts#L98` | нет; Issues нет | 5 нет и ценно (для РФ нужен поставщик) | только платный поставщик; в Яндекс Картах/2ГИС нет открытого API | 3 адаптация | высокая для локального бизнеса клиента, но данных без платных нет | L |
| L6b | Поиск своей карточки и стартовые ключи | `OS LocalSeoService.ts#L81` | нет | 5 | только платный поставщик | 3 | средняя | M |
| L6c | Business Data: отзывы, Q&A, посты, листинги | `OS business.ts#L38` | нет | 6 не подходит для РФ (Google) | только платный поставщик | - | низкая в РФ | - |
| L6d | Региональные частоты и города (spec 0008) | `OS spec 0008` | Вордстат регионы (`docs/research/wordstat-2026-12-09`), #37 | 3 частично | Вордстат (регионы), Вебмастер | 1 наш код | средняя: ключи по городам | M |
| L6e | Навык local-seo как чек-лист карточки (порядок: бизнес, SERP, сравнение с двумя лидерами, отзывы, сетка; категория и claim важнее постов) | `OS .agents/skills/local-seo/SKILL.md` | нет | 5 нет и ценно | бриф клиента, ручная проверка | 3 адаптация текста | средняя | S |
| L7 | IndexNow (ключ, предпроверка файла, запасные площадки) | `OS IndexNowService.ts#L11` | `E app/echo_api/indexnow.py`, `indexnow_service.py`; #39 open, PR #330, #543 closed | 2 у нас лучше (предпроверка ключа взять) | Yandex IndexNow, Вебмастер | 1/3 | средняя: быстрее индексация Яндексом и Bing | S |
| L8 | Embed-ссылки для чужих дашбордов | `OS spec 0022` | нет | 6 не подходит (услуга под ключ, не самообслуживание) | не применимо | - | низкая | - |
| L9 | SEO Wrapped (итоги и пороги побед) | `OS wrappedPerformance.ts#L237` | нет | 5 нет и ценно (как отчет клиенту) | Вебмастер и Метрика вместо GSC | 3 | средняя: честный отчет без шума | M |
| L10 | Проекты, организации, роли | `OS spec 0011` | `E app/echo_api/projects.py#L1`; #436, решение 107 | 1 есть у нас | наши данные | 1 | средняя | - |
| L11 | Онбординг-агент и стратегия | `OS spec 0005` | `docs/ADMIN.md` решение 950, #493 | 1 есть у нас | наши данные | 1 | высокая | - |
| L12 | Free tools с потолком расходов | `OS web/src/lib/free-tools/spend.ts#L20` | бесплатный аудит `E app/echo_api/audit_*.py`; #200 closed, #201-#203 open | 3 частично | свой обход, PSI | 3 | высокая: приводит заявки | S-M |
| L13 | Бесплатный SEO-отчет по email | `OS web/src/lib/seo-report/limits.ts#L7` | PDF и заявки: `E audit_pdf.py`, `audit_leads.py`; #202 open | 3 частично | свой обход, Метрика после подключения | 3 | высокая: заявки | M |
| L14 | Аварийные флаги платного поставщика | `OS featureFlags.ts#L10` | выключатели ECHO_*, #636, PR #714 | 1 есть у нас | не применимо | 1 | средняя | - |

---
## 6. Алгоритмы, которые стоит перенести (кратко, для разработчика)
1. **Сетка точек** (`OS src/shared/local-seo.ts#L122`): формулы шага по широте и долготе выше, строка 0 = север, 7 знаков.
2. **Zoom для Maps-запроса** (`#L98`): `floor(log2(24045*cos(lat)/spacingKm))` в пределах 4-18; обязательно задавать явно, иначе ранги несравнимы.
3. **Порядок платного запроса без повторной оплаты**: шаг без повторов для платной операции; запись task id без записи в БД; сбой превращается в статус «не удалось», а не повтор (`LocalRankWorkflow.ts#L41`, `localSeoCollection.ts#L208`). Для Echo полезно в любой платный источник (Яндекс Search API по платному тарифу).
4. **Пороги «победы»** Wrapped: рост на 10% и не меньше абсолютного прироста (`wrappedPerformance.ts#L10-L12`), минимум 28 дней истории.
5. **Резерв бюджета до вызова** и остановка без результата (`web/src/lib/free-tools/spend.ts`, `budget.ts`): резервировать потолок единицы работы до начала, считать фактический расход, останавливаться перед вызовом, который может его превысить.
6. **Предпроверка файла IndexNow**: GET `https://{host}/{key}.txt`, 404/410 = нет файла, 3xx на другой путь = ошибка, тело (trim) должно быть равно ключу; бот-защита и таймаут не блокируют (`IndexNowService.ts#L79`).

## 7. Не подходит
- Google Map Tiles, Maps-сетка и Business Data для Google как продукт в РФ: данные Google о карточках в РФ ограничены, поставщик платный (правило проекта: сервер этапа 1 не вызывает платные API; «нет данных» вместо подмены).
- Embed-ссылки (L8), Stripe Projects, ChatGPT sign-in, Autumn/Loops/Dub/Meta CAPI/PostHog: hosted-самообслуживание, не наша бизнес-модель (услуга под ключ).
- Cloudflare Workers/Workflows/KV/Durable Objects: у Echo один сервер Beget и Python; идеи переносить как логику, не как инфраструктуру.
- react-leaflet (Hippocratic-2.1): избегать, см. L2.
- AI-генерация отчета внутри сервера (seo-report пишет модель): правила Echo запрещают вызов моделей на сервере этапа 1.

## 8. Неизвестно / не проверил
- Открытые Issues OpenSEO: доступ к GitHub API отклонен, сведений нет.
- Транзитивные зависимости и лицензии в `pnpm-lock.yaml` (около 1500 записей) не проверялись; лицензии прямых зависимостей взяты по последней версии в npm, а не по версии lock-файла. Возможны другие нестандартные лицензии среди транзитивных пакетов, особенно у Cloudflare/Effect-стека.
- Соглашения вкладчиков (CLA/DCO) не искал.
- Нижняя часть `local-seo/SKILL.md` (мультилокации) прочитана не полностью; тесты и UI-компоненты local-seo читались по именам и размерам, не построчно.
- Содержимое `E indexnow_service.py` не читал целиком: есть ли у Echo предпроверка файла-ключа и запасные площадки, не подтверждено.
- Условия Яндекс Карт JS API и 2ГИС API, тарифы Yandex Search API и возможности региона в выдаче не проверялись (запрет заходить на российские сайты).
- Права на название и логотип OpenSEO явно не определены в репозитории.
