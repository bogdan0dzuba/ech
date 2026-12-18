# 01. Конкурентная разведка, домен и обратные ссылки (OpenSEO -> Echo AI)

Префикс ID: C. OpenSEO: коммит 90ec204 (MIT). Echo AI: main a408532. Аудит по коду; тексты навыков читались как данные. Часть мелких ссылок дана как файл:строки без гиперссылки (лимит объема 40 КБ), файл назван рядом. ФАКТ = виден в коде (со ссылкой); ПРЕДПОЛОЖЕНИЕ и РЕКОМЕНДАЦИЯ помечены.

## 0. Главное

1. Домен и ссылки в OpenSEO это тонкая обертка над платными эндпоинтами DataForSEO (Labs, Backlinks): кеш, фильтры, сортировка, учет кредитов. Аналитику (темы, сравнение, выводы) делает модель агента по тексту навыков, кода и порогов там нет.
2. ФАКТ: keyword gap, пересечение доменов и link gap в коде отсутствуют (нет вызовов `domain_intersection`, `competitors_domain`, `page_intersection`; поиск по `src` пуст). Навык просит агента вызвать `get_ranked_keywords` для двух доменов и сравнить вручную ([навык, шаги 3-4][r1]).
3. ФАКТ: конкуренты по выдаче определяются одним вызовом `serp_competitors` (C1); формулы `visibility`, `avg_position`, `etv` считает поставщик.
4. ФАКТ: России нет в списке локаций OpenSEO (в `src/shared/keyword-locations.ts` нет Russia; код 2643 в `RankCheckWorkflow.test.ts:263-273` это страна, которую поставщик отвергает); Яндекса как источника нет. Данные (трафик, ключи, страницы конкурента) для РФ перенести нельзя, переносимы алгоритмы агрегации и учет расходов.
5. В Echo AI нет определения конкурентов по выдаче: конкуренты это текст брифа и до 10 меток панели нейросетей. Самая ценная идея для РФ: конкуренты и "дыры" по пересечению выдачи Яндекса по ядру клиента (запросы Вебмастера и Вордстата). Источник выдачи: Yandex Search API, цена не проверена.

## 1. Что есть в OpenSEO

Цены (USD, верхняя оценка резерва, [pricing.ts:88-96][r2]): Labs 0.012 + 0.00012 за строку; Backlinks 0.024 + 0.000036 за строку; оценка не меньше фактической, списывается фактическая ([pricing.ts:67-82][r3], обертка [client.ts:76-100][r4]).

### C1. Поисковые конкуренты (find_serp_competitors)
- Инструмент [dataforseo-research-tools.ts:1127-1186][r5], вход там же 333-359, запрос `serp_competitors/live` [labs.ts:390-417][r6].
- Вход: 1-100 ключей, location_code + language_code, типы результатов (по умолчанию organic, local_pack), includeSubdomains, limit (50), offset. Код делает только: отсев `excludeDomains` (хост равен домену или оканчивается на ".домен", без `www.`, [631-638][r7]) и сортировку ([575-596][r8]): visibility (по умолчанию), etv, keywords_count по убыванию; avg_position по возрастанию; пустое значение = 0. Выход: домен, число ключей, средняя и медианная позиция, visibility, etv.
- Отсева агрегаторов и СМИ в коде нет (только ручной `excludeDomains`). Цена: [pricing.ts:308-310][r9], limit 50 = 0.018 USD. Кеша в обработчике нет; "не покупать повторно в течение 30 дней" это текст навыка ([landscape, шаг 3 контекста][r10]), не код.

### C2. Конкуренты проекта и проверка кандидатов
- Хранение: upsert по (проект, домен), пустые поля не затирают заметки ([ProjectContextRepository.ts:111-125][r11]), до 100 за вызов.
- Автопоиск при настройке ([websiteResearch.ts:244-340][r12]): модель получает `search_competitors` (1-2 запроса, один вызов за прогон, выдача Google top-10, повтор при сбое поставщика) и `read_business_sites` (до 5 сайтов); просят тех, кто продает то же тем же клиентам (не выдачу, издателей, каталоги); до 5 штук, пояснение до 180 знаков, `sourceUrl`.
- Проверка кодом ([websiteResearchSuggestions.ts:24-43][r13]): конкурент остается, если его `sourceUrl` есть среди страниц, прочитанных в этом прогоне, домен источника равен домену конкурента и не равен домену клиента. Без успешного поиска прогон падает, при недоступности поиска список пуст (400-420).

### C3. Обзор домена (оценка трафика, число ключей)
- [DomainService.ts:31-106][r14]: `domain_rank_overview`, трафик = round(organic.etv), ключи = round(organic.count), hasData = count > 0; всегда хост со всеми поддоменами, все области делят один кеш. Кеш R2 12 часов, пишется только при hasData, через `waitUntil` (15, 93-103). Цена одной строки 0.01212 USD. MCP: `get-domain-overview.ts:46`.

### C4. Ключи домена (ranked_keywords)
- Страница: [domainKeywordsPage.ts:44-136][r15], эндпоинт [labs.ts:287-327][r16], маппер `domainKeywordMapper.ts`: ключ, позиция, объем, CPC, KD (`keyword_properties.keyword_difficulty`, запасной `keyword_info`), etv, URL.
- MCP `get_ranked_keywords` ([906-986][r17]): фильтры maxRank (rank_absolute <= N), minSearchVolume, excludeBrandTerms (not_ilike), сортировки по rank, объему, etv, CPC (488-547); колонка intent из `search_intent_info.main_intent` (655-678). Подсказки: топ-100 по etv ([DomainService.ts:108-202][r18]).
- Кеш 12 часов, ключ включает фильтры, сортировку, страницу, область; читается до платного вызова. Цена 100 строк = 0.024 USD. Это и есть "ключи конкурента" для gap (C7).

### C5. Лучшие страницы (relevant_pages)
- [domainPagesPage.ts:136-227][r19], [labs.ts:334-365][r20]: адрес, трафик (`metrics.organic.etv`), число ключей страницы; сортировка по трафику или ключам; фильтры по подстроке адреса, диапазонам трафика и ключей (81-120); кеш 12 часов. MCP-инструмента для страниц домена нет (ФАКТ), только веб-интерфейс.

### C6. Область (scope) и бюджет фильтров
- Области exact_url, subfolder, domain, subdomains (researchScope.ts). Цель Labs всегда охватывает хост с поддоменами, узкие области делаются фильтрами: ranked_keywords по `serp_item.domain` (хост и www.хост) и `relative_url` (равно, `путь/%`, `путь?%`), relevant_pages по `page_address like`; regex непригоден ([researchScopeFilters.ts:103-173][r21]). Предел поставщика 8 условий: код считает листья и бросает ошибку, не обрезает (filters.ts:64-77).

### C7. Keyword gap
- ФАКТ: в коде нет (см. 0.2). Только текст навыка: ключи конкурента (`maxRank`, `minSearchVolume`, `excludeBrandTerms`) против ключей клиента или проверка общих терминов через `get_serp_results`; базис клиента из Search Console, если подключен (навык:37-53). Сравнение делает модель, порогов и тестов нет.

### C8. Темы, типы контента, намерение
- Намерение берет поставщик (`main_intent`, [labs.ts:43-46][r22]); для стран из Google Ads KD и намерение пусты. Темы и типы контента определяет модель: продукт/категория, альтернативы и сравнения, шаблоны и калькуляторы, обучение, бренд, локальные (навык:55-61); типы доменов: прямые, издатели, маркетплейсы и каталоги, форумы, документация (landscape:55-60).

### C9. Ссылочный профиль: сводка и динамика
- [backlinksServiceData.ts:81-164][r23]: параллельно `summary/live` и `history/live` (окно: вчера минус год ... вчера, 303-317). Поля: rank (0-100), backlinks, referring_pages, referring_domains, broken, spam score, new/lost; точка "сегодня" дописывается из сводки, если история непуста и поддомены включены (377-390).
- Параметры: include_indirect_links, exclude_internal_backlinks, live, rank_scale one_hundred ([backlinks.ts:143-152][r24]). ФАКТ: в запросах Backlinks нет location и language, индекс не привязан к региону.
- Папка (subfolder): итоги из двух отфильтрованных `total_count` (as_is и one_per_domain, `limit: 1`), остальное пусто ([backlinksSubfolderOverview.ts:14-57][r25]).
- Кеш 6 часов (64-65); сводка 0.024036 USD. Тест `BacklinksService.billing.test.ts:77-100`: обзор делает ровно два платных вызова, повтор из кеша.

### C10. Источники ссылок
- Три таблицы: ссылки (`one_per_domain` или `as_is`; live, lost, all), ссылающиеся домены, страницы с ссылками ([backlinks.ts:212-319][r26]).
- Спам-порог 40 ([backlinks.ts schemas:43][r27]): ссылки скрываются при `spam >= 40`, неизвестный счет остается (`spam < 40 OR spam = null`, [213-221][r28]); домены `spam <= 40` (251-256); по умолчанию включено; это эвристика, не оценка ссылки; занимает 2 из 8 условий фильтра (188-192).
- Фильтры ([backlinksApiFilters.ts:71-179][r29]): термы в URL источника (include OR, exclude AND), диапазоны авторитета домена и ссылки, спама, dofollow, скрыть потерянные и битые, точный домен. Для папки разбивка по доменам невозможна, ошибка с пояснением (233-242). Кеш 6 часов; 100 строк = 0.0276 USD.

### C11. Link prospecting, link gap
- Кода нет. Навык: запросы-шаблоны ("<тема> resources", "<конкурент> alternatives" и т. д.), SERP по 10, backlinks сильнейших конкурентов, 5 поводов письма, поиск контактов через `map_website`, `scrape_page`, `search_web`, черновики ([навык:65-123][r30]). "Ссылки конкурента, которых нет у клиента" не вычисляются даже в навыке.

### C12. Региональность
- До платного вызова `assertLabsLocationCode` (страна должна обслуживаться Labs) и `assertLanguageForLocation` (иначе поставщик отвергает пару как платную ошибку) ([market.ts:13-30][r31], [dataforseo-research-tools.ts:453-479][r32]). Уровень страны, без города.

### C13. Конкуренты в ответах нейросетей (смежное)
- Фильтр `competitorGap`: вопросы, где свой бренд не назван и не процитирован, а конкурент назван или процитирован ([aiVisibilityResults.ts:147-160][r33]); источники делятся на own, competitor, other по владельцу домена (там же, 320-342).

### C14. Кеш и защита от повторных платных вызовов
- Резерв верхней оценки до вызова, расчет по факту; тип `priced(...)` не дает добавить эндпоинт без цены (pricing.ts:164-170). Кеш R2 перед чтением домена (12 ч) и ссылок (6 ч); пустой результат не кешируется. `find_serp_competitors` и `get_ranked_keywords` в MCP кеша не имеют.

### C15. Навыки как шаблон отчета
- Контекст проекта, журнал исследований за 30 дней, запись конкурентов с заметкой; отчет: вердикт, не более 3 ходов (факты, что делать, почему), таблица, "как сделан отчет"; доказательство отдельно от вывода, не копировать контент, малая выборка = "направленно" ([competitor-analysis:70-95][r34]).

## 2. Что есть в Echo AI

Модуля определения конкурентов по выдаче, сравнения ключей или ссылок конкурентов нет (поиск по `app/echo_api`, `api/seo`, `docs`, решениям).

- E1 Конкуренты брифа: свободный текст [brief.py:26][r35], в целях стратегии как есть, до 2000 знаков ([strategy.py:190-201][r36]); правил проверки нет. Выдачи "нет: официального бесплатного API не нашли; платный Search API не изучали; конкуренты потенциальные" ([SEO-INTEGRATIONS.md:122][r37]).
- E2 Панель нейросетей: до 10 конкурентов (метка, названия, домены) ([ai_panel.py:26][r38]); разбор ответа кодом: класс хоста client, competitor, other по регистрируемому домену целиком, порядок первого упоминания как наблюдение ([ai_answer.py:194-337][r39], [domain_names.py:119][r40]); клиенту конкуренты не показываются (ai_results.py:12-13); рейтинг конкурентов из одного замера не строим (AI-VISIBILITY.md:44). Issue #659 (открыт, код в main, тест), #610, #662.
- E3 Спрос: `WordstatClient` GetTop/GetDynamics/GetRegionsDistribution ([wordstat.py][r41]); цена 20 руб за 1000 (GetTop, GetDynamics), 50 руб (регионы), потолок 100 руб/мес на всех, резерв до вызова, 5 запросов в минуту ([spend_guard.py:1-12][r42], решение 26). Для клиента не подключен: Issue #769 (W1-W5, открыт; исследование). Числа после 07.10.2026 выше в 1,8-2,8 раза у части фраз: сравнивать внутри одного периода.
- E4 Собственные запросы Яндекса: популярные запросы Вебмастера (показы, клики, позиция, 28 дней, до 500, без связи запрос-страница, фильтр ПДн) ([webmaster_queries.py:1-50][r43]), флаг `ECHO_WM_QUERIES` выключен; Issue #679, #613 (открыты); наружу (в модель, ech-content) только по решению владельца и юриста.
- E5 Стратегия (аналог "точек роста"): балл темы = 1 + lg(спрос + 1) при наличии спроса + намерение (сравнение 1.0, покупка 1.0, обучение 0.5, навигация 0.0) + 1 за связь с услугами + 1 за показы в Яндексе (если не в топ-10); high >= 4.0, medium >= 2.0 ([strategy.py:344-366][r44], [23-43][r45]). Решение: новая, обновить, отказ, проверка; тест допуска (нет актива = отказ) ([380-403][r46]). Ключ темы: Snowball, без коммерческих и гео слов, Жаккар ([query_norm.py:36-75][r47]). Данных о конкурентах в баллах нет.
- E6 Внешние ссылки на свой сайт: рабочего сбора нет. Есть проба прав Вебмастера: `links/external/history/` (LINKS_TOTAL_COUNT) и `links/external/samples/` ([webmaster_probe.py:41-42][r48]), только после отказа 403 (решение 805 (6), Issue #758); в окне прав право `webmaster:hostinfo` подписано "Получение информации о внешних ссылках на сайт" (снимок владельца, решение 805). Результат живой пробы (`p_extlinks_http`) в репозитории не найден: отвечает ли Яндекс, неизвестно (тест формата).
- E7 Обход: только введенный сайт, до 100 страниц, пауза от 0,4 с, robots.txt, чужие хосты не запрашиваются (AUDIT-PUBLIC.md:57-63, R19). Запись "не делаем: обход сторонних сайтов (конкурентов) для поля конкурентов" ([COMPANY-PROFILE.md:372][r49]). Свои страницы для теста допуска: strategy.py:289-327.
- Рамки: решения 26, 56, 83, 734.
- Issue/PR: задач про конкурентов по выдаче, пересечение ключей и ссылки нет (поиск по словам "конкурент", "ссылок", "выдач", "Search API"). Близкие: #962 (головной OpenSEO), #769, #679, #613, #659, #758, #856, #859, #516.

## 3. Таблица сравнения

Статус: 1 есть у нас; 2 у нас лучше; 3 частично; 4 в разработке; 5 нет и ценно; 6 не подходит. Для крупных ссылок см. разделы 1-2.

| ID | Возможность | OpenSEO | Echo AI | Статус | Данные в РФ без DataForSEO | Путь | Польза клиенту | Труд. |
|---|---|---|---|---|---|---|---|---|
| C1 | Поисковые конкуренты по пересечению выдачи | [labs.ts:390-417][r6], [tools:1127-1186][r5] | нет; [E1][r37] | 5 нет и ценно | Yandex Search API (выдача по запросу; цена не проверена) + ядро из Вебмастера и Вордстата | 3 алгоритм (агрегация доменов) + 5 клиент Search API и бюджет | Высокая: видно, с кем реально делит выдачу клиент; основа выбора тем и углов статей | L |
| C2 | Список конкурентов проекта и проверка по источнику | [suggestions:24-43][r13] | [brief.py:26][r35], [ai_panel.py:26][r38] | 3 частично | бриф клиента; выдача (C1); чтение чужих сайтов сервером запрещено | 3 правила проверки | Средняя: точнее панель нейросетей и отчеты | S-M |
| C3 | Обзор домена: трафик, число ключей | [DomainService.ts:31-106][r14] | свой сайт: Вебмастер, Метрика, GSC | 2 у нас лучше (свой сайт; для чужого см. C4) | Вебмастер, Метрика, GSC | - | Реальные числа точнее оценки | - |
| C4 | Ключи чужого домена: позиция, спрос, KD, трафик | [page:44-136][r15], [labs.ts:287-327][r16] | нет | 6 не подходит: нет источника по Яндексу, число чужой модели без источника показывать нельзя; заменяется C7 | только платный поставщик | - | - | - |
| C5 | Лучшие страницы конкурента | [pages:136-227][r19] | нет | 5 нет и ценно (через выдачу, без оценки трафика) | Yandex Search API: URL из выдачи по ядру | 3 агрегация по URL | Средняя-высокая: виден тип страницы-победителя | M |
| C6 | Области и бюджет из 8 фильтров | [scope:103-173][r21] | нет | 6 не подходит: привязано к DataForSEO | - | - | - | - |
| C7 | Keyword gap: запросы ядра, где конкурент в топе, а клиента нет | в коде нет; [текст навыка][r1] | нет; рядом [баллы тем][r44] | 5 нет и ценно | выдача Яндекса по ядру + свои позиции ([Вебмастер][r43]) + Вордстат GetTop | 5 по алгоритму 4.1 | Высокая: прямо дает темы статей там, где клиента нет | L |
| C8 | Темы, типы контента, намерение | [labs.ts:43-46][r22], навыки | [strategy.py:23-33][r45], [query_norm.py][r47] | 3 частично | заголовки и адреса из выдачи; намерение по правилам Echo | 3 шаблон групп как вход треду | Средняя | M |
| C9 | Ссылочный профиль и динамика | [data:81-164][r23] | только [проба][r48] | 5 нет и ценно (свой сайт) | свой сайт: Вебмастер `links/external` (ответ не подтвержден); чужой: только платный | 5 сбор по ответу API | Средняя: динамика в недельном отчете; влияние на заявки не доказано | M |
| C10 | Источники ссылок, спам-порог 40 | [backlinks.ts:212-319][r26], [filters:71-179][r29] | нет | 5 нет и ценно (свой сайт); 6 для конкурентов | свой сайт: Вебмастер `links/external/samples` (не подтверждено); конкуренты: платный | 3 формат строк, порог | Низкая-средняя: услуга это статьи, ссылки диагностика | M |
| C11 | Поиск площадок, письма, link gap | [навык:65-123][r30]; кода нет | нет | 6 не подходит: вне услуги, контакты людей это ПДн, чтение чужих сайтов запрещено | - | - | Низкая | - |
| C12 | Региональность и проверка пары до платного вызова | [market.ts:13-30][r31] | регион брифа, Вордстат 225 и регионы ([wordstat.py][r41]) | 3 частично | регион брифа -> регион выдачи Яндекса (формат не проверен) | 3 проверка до вызова | Высокая для региональных клиентов | S |
| C13 | Конкуренты в ответах нейросетей (gap, владелец источника) | [results:147-160][r33], 320-342 | [ai_answer.py:194-337][r39]; #659 | 3 частично | собственные замеры панели | 3 фильтр "конкурент есть, нас нет" по вопросу, без рейтинга | Высокая: присутствие в нейросетях | S-M |
| C14 | Кеш и защита от повторных платных вызовов | [client.ts:76-100][r4], [pricing.ts:67-82][r3] | [spend_guard.py:1-12][r42] | 1 есть у нас | - | 1 наш код | Защита бюджета | - |
| C15 | Навыки "конкуренты", "ландшафт" как шаблон отчета | [competitor-analysis:70-95][r34] | CONTENT-GENERATION.md | 5 нет и ценно (после C1, C7) | вход: снимок C1, C7 в ech-content | 3 текст навыка + правила Echo | Средняя: единый отчет о конкурентах | S |

## 4. Алгоритмы, которые стоит перенести

### 4.1. Конкуренты по выдаче (C1) и gap (C7): РЕКОМЕНДАЦИЯ
В OpenSEO формулы у поставщика; состав полей и сортировки взяты из [labs.ts:75-83][r50] и [575-596][r8].
1. Ядро: (а) запросы Вебмастера клиента (#679), (б) связанные фразы Вордстата GetTop от семян (#769 W1; numPhrases до 2000, 20 руб/1000), (в) набор тем. Взять 20-50 запросов по спросу или показам (в OpenSEO предел 100 ключей).
2. Выдача: топ-10 органики Яндекса по каждому запросу для региона клиента (Yandex Search API, цена не проверена). Кеш по (запрос, регион, месяц), как `cached()` Вордстата (строка 19).
3. Домен: регистрируемый домен и IDNA ([domain_names.py:119][r40], ai_answer.py:158); правило исключений OpenSEO (хост = домен или оканчивается на ".домен").
4. Агрегат по домену: `keywords_count` = число запросов, где домен в топ-10; `avg_position`, `median_position` по ним; доля = keywords_count / число запросов. Сортировка: keywords_count по убыванию, avg_position по возрастанию, пусто = 0. Собственную visibility вводить только с открытой формулой (например, сумма (11 - позиция)/10 с весом спроса); формулы поставщика не знаю.
5. Тип домена (прямой, издатель, маркетплейс или каталог, форум, документация) задает человек или тред на подписке, не сервер (сервер не вызывает модели). Домен клиента исключить.
6. Подтверждение: конкурент записывается, только если есть ссылка на реально полученную страницу выдачи, домен источника равен домену конкурента и не равен домену клиента ([suggestions:30-41][r13]).
7. Gap (в OpenSEO кода нет): запрос ядра, где в топ-10 есть подтвержденный конкурент, а клиента нет (нет в выдаче, и по Вебмастеру нет показов или средняя позиция выше `FIRST_PAGE = 10`, strategy.py:28). Приоритет: балл темы Echo ([344-366][r44]) + число различных конкурентов в топ-10. Если своя страница есть, решение "обновить", не "новая" (тест допуска [380-403][r46]; близость по `query_norm.key`).
8. Лучшие страницы (C5): группировать URL из топ-10, считать число запросов и лучшую позицию; тип страницы (калькулятор, сравнение, обзор) определяет тред по заголовкам из выдачи, без обхода чужого сайта.
9. Выход: "нет данных", где выдача не получена; числа с датой и регионом; без обещаний позиций и трафика.

### 4.2. Проверка конкурентов (C2)
Порядок (C2): один поиск за прогон (1-2 запроса); не более 5 прочитанных сайтов; не более 5 конкурентов; пояснение до 180 знаков; `sourceUrl` только из прочитанных; затем `keepVerifiedCompetitors`. Недоступность поиска дает пустой список, а не угаданный.

### 4.3. Ссылки (C9, C10), если появится источник
- Спам: порог 40; строки `score < 40 OR score IS NULL`; домены `score <= 40` ([backlinks.ts:213-256][r28]); порог занимает 2 условия из 8.
- Итоги за цену одной строки: `total_count` при `limit: 1` в режимах as_is (ссылки) и one_per_domain (домены) ([backlinksSubfolderOverview.ts:21-33][r25]).
- Окно истории и точка "сегодня": C9.

### 4.4. Учет расходов (C14), паттерн
Резерв верхней оценки до вызова и расчет по факту; кешировать только непустое; регион проверять до платного вызова. У Echo резерв уже есть (spend_guard.py:1-12); добавить цену выдачи строкой `PRICE_RUB_PER_1000` после проверки цены.

### 4.5. Отчет о конкурентах (C15)
Шаблон навыка ([competitor-analysis:70-95][r34]) с правилами Echo поверх: факты статей только из брифа клиента (решение 734), конкурентные данные идут только в выбор темы и угла, не в текст статьи; не копировать, предлагать более сильный угол.

## 5. Не подходит

- Оценка трафика, позиций и ключей чужого домена (C3 чужой, C4, C6): нет источника по Яндексу и РФ; число без источника клиенту показывать нельзя (AGENTS.md "Отчеты клиентам", честность чисел); DataForSEO платный, нужно согласие владельца (#962).
- Link prospecting и письма (C11): услуга Echo AI это статьи под ключ; контакты людей это ПДн (решение 78); навык опирается на `search_web`, `scrape_page`, `map_website`, то есть на обход чужих сайтов (решение 56, [COMPANY-PROFILE.md:372][r49]).
- Обход страниц конкурентов нашим сервером: запрещен записью "не делаем" и нормой R19; менять только решением владельца.
- R2 и Cloudflare-кеш, кредиты Autumn, MCP-виджеты: другая архитектура (Echo: один сервер Beget, Python, PostgreSQL).
- Модель на сервере для типов доменов: сервер на этапе 1 не вызывает API моделей; классифицирует тред на подписке.

## 6. Неизвестно / не проверил

- Цена Yandex Search API для обычной веб-выдачи: в репозитории нет, цена не проверена. Есть только Вордстат 20 и 50 руб за 1000 ([spend_guard.py:3-4][r51]) и оценка 5,08 руб за генеративный ответ Алисы AI по сообщению владельца, "НДС и регион уточнить" ([AI-VISIBILITY.md:154][r52]); это другие методы, цену выдачи с них переносить нельзя.
- Что отдает веб-выдача Search API (число результатов, регион, формат, асинхронность), условия хранения и показа клиенту: страницы Яндекса не открывал (решение 56); в репозитории "не изучали". Все утверждения о выдаче Яндекса это предположения.
- Расход на 1/10/50/100/1000 клиентов не считан: месяц = клиентов x запросов ядра x запусков x цена запроса выдачи (неизвестна). Вордстат по данным репозитория: 40 семян x 1 GetTop x 20 руб/1000 = 0,8 руб на клиента за снимок (мой расчет; #769 дает 1,6 руб с GetDynamics); 1000 клиентов = 800 руб при потолке 100 руб/мес (решение 26).
- Отвечает ли Вебмастер на `links/external/*` нашим токеном (у Лиды 403 на данные сайта, решение 805); что именно отдает и какие лимиты: не проверено. То, что в API Search Console нет отчета по ссылкам, взято из задания, в репозитории не проверялось.
- Покрытие .ru в индексе DataForSEO Backlinks, Яндекс и Россия в Labs: сетью кроме GitHub не пользовался, не проверено; из кода видно лишь отсутствие региона в Backlinks и России в списке локаций.
- Тесты OpenSEO прочитаны выборочно, не запускались. Формул visibility, etv, KD, спам-счета в коде нет. Интерфейс (`src/client/features/domain`, `backlinks`) изучен по составу файлов.

## Ссылки на код

OpenSEO: ссылки на коммит 90ec204 (полный 90ec204eea64ac7ee6347f01ddd50f3c8edbd246, GitHub принимает сокращенный). Echo AI: коммит a408532.

[r1]: https://github.com/every-app/open-seo/blob/90ec204/.agents/skills/competitor-analysis/SKILL.md#L49-L53
[r2]: https://github.com/every-app/open-seo/blob/90ec204/src/server/lib/dataforseo/pricing.ts#L88-L96
[r3]: https://github.com/every-app/open-seo/blob/90ec204/src/server/lib/dataforseo/pricing.ts#L67-L82
[r4]: https://github.com/every-app/open-seo/blob/90ec204/src/server/lib/dataforseo/client.ts#L76-L100
[r5]: https://github.com/every-app/open-seo/blob/90ec204/src/server/mcp/tools/dataforseo-research-tools.ts#L1127-L1186
[r6]: https://github.com/every-app/open-seo/blob/90ec204/src/server/lib/dataforseo/labs.ts#L390-L417
[r7]: https://github.com/every-app/open-seo/blob/90ec204/src/server/mcp/tools/dataforseo-research-tools.ts#L631-L638
[r8]: https://github.com/every-app/open-seo/blob/90ec204/src/server/mcp/tools/dataforseo-research-tools.ts#L575-L596
[r9]: https://github.com/every-app/open-seo/blob/90ec204/src/server/lib/dataforseo/pricing.ts#L308-L310
[r10]: https://github.com/every-app/open-seo/blob/90ec204/.agents/skills/competitive-landscape/SKILL.md#L27
[r11]: https://github.com/every-app/open-seo/blob/90ec204/src/server/features/project-context/repositories/ProjectContextRepository.ts#L111-L125
[r12]: https://github.com/every-app/open-seo/blob/90ec204/src/server/features/projects/services/websiteResearch.ts#L244-L340
[r13]: https://github.com/every-app/open-seo/blob/90ec204/src/server/features/projects/services/websiteResearchSuggestions.ts#L24-L43
[r14]: https://github.com/every-app/open-seo/blob/90ec204/src/server/features/domain/services/DomainService.ts#L31-L106
[r15]: https://github.com/every-app/open-seo/blob/90ec204/src/server/features/domain/services/domainKeywordsPage.ts#L44-L136
[r16]: https://github.com/every-app/open-seo/blob/90ec204/src/server/lib/dataforseo/labs.ts#L287-L327
[r17]: https://github.com/every-app/open-seo/blob/90ec204/src/server/mcp/tools/dataforseo-research-tools.ts#L906-L986
[r18]: https://github.com/every-app/open-seo/blob/90ec204/src/server/features/domain/services/DomainService.ts#L108-L202
[r19]: https://github.com/every-app/open-seo/blob/90ec204/src/server/features/domain/services/domainPagesPage.ts#L136-L227
[r20]: https://github.com/every-app/open-seo/blob/90ec204/src/server/lib/dataforseo/labs.ts#L334-L365
[r21]: https://github.com/every-app/open-seo/blob/90ec204/src/server/lib/dataforseo/researchScopeFilters.ts#L103-L173
[r22]: https://github.com/every-app/open-seo/blob/90ec204/src/server/lib/dataforseo/labs.ts#L43-L46
[r23]: https://github.com/every-app/open-seo/blob/90ec204/src/server/features/backlinks/services/backlinksServiceData.ts#L81-L164
[r24]: https://github.com/every-app/open-seo/blob/90ec204/src/server/lib/dataforseo/backlinks.ts#L143-L152
[r25]: https://github.com/every-app/open-seo/blob/90ec204/src/server/features/backlinks/services/backlinksSubfolderOverview.ts#L14-L57
[r26]: https://github.com/every-app/open-seo/blob/90ec204/src/server/lib/dataforseo/backlinks.ts#L212-L319
[r27]: https://github.com/every-app/open-seo/blob/90ec204/src/types/schemas/backlinks.ts#L43
[r28]: https://github.com/every-app/open-seo/blob/90ec204/src/server/lib/dataforseo/backlinks.ts#L213-L221
[r29]: https://github.com/every-app/open-seo/blob/90ec204/src/server/features/backlinks/services/backlinksApiFilters.ts#L71-L179
[r30]: https://github.com/every-app/open-seo/blob/90ec204/.agents/skills/link-prospecting/SKILL.md#L65-L123
[r31]: https://github.com/every-app/open-seo/blob/90ec204/src/server/lib/market.ts#L13-L30
[r32]: https://github.com/every-app/open-seo/blob/90ec204/src/server/mcp/tools/dataforseo-research-tools.ts#L453-L479
[r33]: https://github.com/every-app/open-seo/blob/90ec204/src/server/features/ai-visibility/services/aiVisibilityResults.ts#L147-L160
[r34]: https://github.com/every-app/open-seo/blob/90ec204/.agents/skills/competitor-analysis/SKILL.md#L70-L95
[r35]: https://github.com/bogdan0dzuba/ech/blob/a408532/app/echo_api/brief.py#L26
[r36]: https://github.com/bogdan0dzuba/ech/blob/a408532/app/echo_api/strategy.py#L190-L201
[r37]: https://github.com/bogdan0dzuba/ech/blob/a408532/docs/SEO-INTEGRATIONS.md#L122
[r38]: https://github.com/bogdan0dzuba/ech/blob/a408532/app/echo_api/ai_panel.py#L26
[r39]: https://github.com/bogdan0dzuba/ech/blob/a408532/app/echo_api/ai_answer.py#L194-L337
[r40]: https://github.com/bogdan0dzuba/ech/blob/a408532/app/echo_api/domain_names.py#L119
[r41]: https://github.com/bogdan0dzuba/ech/blob/a408532/api/seo/wordstat.py#L1-L40
[r42]: https://github.com/bogdan0dzuba/ech/blob/a408532/api/seo/spend_guard.py#L1-L12
[r43]: https://github.com/bogdan0dzuba/ech/blob/a408532/app/echo_api/webmaster_queries.py#L1-L50
[r44]: https://github.com/bogdan0dzuba/ech/blob/a408532/app/echo_api/strategy.py#L344-L366
[r45]: https://github.com/bogdan0dzuba/ech/blob/a408532/app/echo_api/strategy.py#L23-L43
[r46]: https://github.com/bogdan0dzuba/ech/blob/a408532/app/echo_api/strategy.py#L380-L403
[r47]: https://github.com/bogdan0dzuba/ech/blob/a408532/app/echo_api/query_norm.py#L36-L75
[r48]: https://github.com/bogdan0dzuba/ech/blob/a408532/app/echo_api/webmaster_probe.py#L41-L42
[r49]: https://github.com/bogdan0dzuba/ech/blob/a408532/docs/COMPANY-PROFILE.md#L372
[r50]: https://github.com/every-app/open-seo/blob/90ec204/src/server/lib/dataforseo/labs.ts#L75-L83
[r51]: https://github.com/bogdan0dzuba/ech/blob/a408532/api/seo/spend_guard.py#L3-L4
[r52]: https://github.com/bogdan0dzuba/ech/blob/a408532/docs/AI-VISIBILITY.md#L154
