# Проверка приложения Google: материалы для подачи (Issue #359)

Обновлено: 15.12.2026, Claude; 17.12.2026 путь согласия на GA4 по решению 802; 19.12.2026 согласие убрано решением 1044. Issue #359 (Refs), основание: #337, #332, #354; решения 100 и 103 (docs/DECISIONS.md), решение 56 (личные действия владельца). Код: `app/echo_api/google_oauth.py`, `google_routes.py`, `google_api.py`. Подключение целиком: docs/oauth-google.md.

Решение владельца 15.12.2026: приложение сразу в In production с двумя правами (`https://www.googleapis.com/auth/webmasters.readonly`, `https://www.googleapis.com/auth/analytics.readonly`), параллельно подаем на проверку. Проект Google Cloud `echo-ai-517121`, домен echo-ai.tech подтвержден владельцем в Search Console, адрес возврата `https://api.echo-ai.tech/auth/google/callback`, кабинет `https://app.echo-ai.tech`. Это решение владельца выбирает набор «оба права»: порядок «быстрого запуска» только с Search Console (docs/oauth-google.md, раздел «Набор прав») к нему не применяется, пока владелец не решит иначе.

Связь с решениями 802 и 1044: решение 802 (17.12.2026) просило `analytics.readonly` только после галочки согласия на GA4; решение 1044 (19.12.2026, решение владельца «берем при подключении все, что нужно для работы») это согласие убрало. Заявленные права не меняются (те же два, `analytics.readonly` остается в заявке и в Data Access), кнопка «Подключить Google» просит оба права сразу; новый счетчик GA4 кабинет по-прежнему не предлагает. Пока приложение не прошло проверку, экран «приложение не проверено» теперь видит каждый, кто подключает Google. Решения 802 и 1044 не решают, нужна ли проверка `analytics.readonly` вообще: подавать ли ее, ставить ли счетчик GA4 на echo-ai.tech ради показа или перейти на запасной путь решения 103 (только Search Console, docs/oauth-google.md) решает владелец (случаи 1 и 2 решения 98).

Требования Google (прочитано 15.12.2026, пути и названия сверять в консоли, они меняются): https://developers.google.com/identity/protocols/oauth2/production-readiness/sensitive-scope-verification и https://support.google.com/cloud/answer/7454865. Публичная домашняя страница; политика конфиденциальности на том же домене, что домашняя, со ссылкой на экране согласия; подтвержденные авторизованные домены; брендинг (имя, логотип, контакты); все права объявлены в Data Access; обоснование каждого чувствительного права и почему меньшего мало; видео на английском (YouTube, Unlisted) с экраном согласия, именем приложения, OAuth client ID в адресной строке и использованием каждого права; срок проверки до 10 дней, может быть дольше.

Второй путь подключения (решение 1241): человек без кабинета открывает ссылку сотрудника, страница `https://api.echo-ai.tech/access-link`, и подтверждает те же два права; ресурс его сайта выбирается сам или сотрудником, доступ при отключении стирается только у нас, разрешение в аккаунте Google убирает он сам. До подачи заявки добавить этот путь в обоснование (раздел 2), видео (раздел 3, шаг 9 об отзыве) и политику (раздел 4).

## 0. Что сказано в Issue #359 и где это в документе

| Пункт Issue #359 | Где | Статус |
|---|---|---|
| Обоснование каждого права, английский и русский | раздел 2 | готово |
| Сценарий видео | раздел 3 | готово, есть риски (язык кабинета, нет показа чисел) |
| Текст раздела политики о данных Google, передается юристу (#16) | раздел 4 | черновик готов, ждет юриста и публикации на сайте |
| Чек-лист готовности к подаче | раздел 1 | готов, пункты «нет» перечислены в нем |
| Владелец: домен, юрист, запись видео, подача | раздел 5 | по шагам, выполняет владелец |

## 1. Чек-лист готовности к подаче

Статусы: есть (подтверждено репозиторием), нет (надо сделать), владелец (только личные действия, решение 56). «Не проверено» значит, что сервер и консоль Google отсюда не видны.

| # | Что требует Google | Статус | Факт и что сделать |
|---|---|---|---|
| 1 | Публичная домашняя страница на домене приложения | есть, с оговоркой | Главная echo-ai.tech собирается в `site/lib/home.mjs`. Пока не задано `SITE_INDEX=1`, все страницы с `noindex, nofollow` (`site/config.mjs`, `layout.mjs`). Для проверки Google страница должна открываться без входа; В требованиях Google об индексации не сказано, но страница должна быть доступна без входа; открывать ли сайт для поисковиков до подачи, решает владелец. Что страница открывается из сети и не за паролем, не проверено |
| 1а | Главная описывает функции приложения, включая подключение Google, и ссылается на политику | нет | Требование Google к домашней странице. На главной (`site/lib/home.mjs`) подключения Search Console и GA4 нет, а страница кабинета (`cabinetPage` в `site/lib/pages.mjs`) говорит «Кабинет находится в разработке... пока войти нельзя» с неактивной кнопкой «Войти (скоро)»: для приложения в In production это противоречие. Сделать: описать на главной кабинет и подключение Search Console и GA4 только на чтение (зачем, что читаем, как отключить), в `cabinetPage` дать рабочую ссылку на `https://app.echo-ai.tech`, оставить ссылку на политику в подвале |
| 2 | Политика конфиденциальности на том же домене | есть, но неполная | `/politika-konfidencialnosti/` (`site/lib/pages.mjs`, `privacyPage`), ссылка в подвале каждой страницы. Редакция от 08.12.2026, «черновик до проверки юристом» |
| 3 | В политике есть раздел о данных Google, Limited Use | нет | Раздела нет. Текст про «Данные клиентов сервиса» говорит «личный кабинет находится в разработке», а «в зарубежные сервисы персональные данные не передаются»: это устарело и не про данные Google. Нужны: раздел из раздела 4 после юриста (#16) и правка этих двух фраз |
| 4 | Реквизиты оператора в политике | нет | Берутся из `OPERATOR_NAME`, `OPERATOR_INN` при сборке; пока не заданы, политика пишет «будут указаны перед открытием сайта». Задать значения: владелец |
| 5 | Контакты (почта поддержки и разработчика) | владелец | Почта для экрана согласия и для писем Google (`CONTACT_EMAIL` на сайте, в репозитории значения нет); адрес должен читаться владельцем, Google пишет туда |
| 6 | Ссылка на политику на экране согласия | владелец | Раздел Branding в консоли: ссылки на главную `https://echo-ai.tech/` и политику `https://echo-ai.tech/politika-konfidencialnosti/` |
| 7 | Авторизованный домен подтвержден | владелец | echo-ai.tech подтвержден в Search Console (сделано владельцем 15.12.2026). Внести `echo-ai.tech` в авторизованные домены в консоли; `api.echo-ai.tech` и `app.echo-ai.tech` покрыты этим доменом. Подтвердить, что запись TXT в Search Console не убрана |
| 8 | Брендинг: имя, логотип | частично | Имя «Echo AI» (`SITE.name`, `web/src/brand.ts`). Логотип: `site/assets/favicon.svg` и `apple-touch-icon.png` (180x180). Файл для консоли: квадратный PNG не больше 1 МБ (рекомендуется 120x120); готового именно под консоль нет, подходит `apple-touch-icon.png`, но выбор логотипа за владельцем. Имя на экране согласия должно совпадать с именем на главной |
| 9 | Все права объявлены в Data Access | владелец | Ровно два: `webmasters.readonly`, `analytics.readonly` (код запрашивает только их; белый список вызовов `test_google_whitelist.py`). Другие права в консоли не должны стоять. Исключение: перед включением `ECHO_GOOGLE_SITE_ADD` добавляются `webmasters` и `siteverification.verify_only`, тогда прав четыре (раздел 2, дополнение). В консоли сверить класс каждого права (`webmasters.readonly` показано как «не чувствительное», `analytics.readonly` как «чувствительное», решение 100) |
| 10 | Обоснование каждого права | есть | Раздел 2, тексты для вставки |
| 11 | Видео на английском, YouTube Unlisted | нет | Сценарий в разделе 3; записывает и выкладывает владелец |
| 12 | Приложение запрашивает ровно то, что в заявке | не проверено на сервере | При `ECHO_GOOGLE_SCOPES` не заданной или `gsc,ga4` сервер предлагает и запрашивает оба права при любом подключении (решение 1044). Если на сервере уже выполнено `set-public` со значением `gsc` (порядок быстрого запуска), GA4 не запрашивается и в видео не покажется. Перед записью проверить: `google_offered` в `/api/me` дает `["gsc","ga4"]` |
| 13 | Ключи приложения на сервере, кабинет с шагом Google | не проверено | `GOOGLE_CLIENT_ID` и `GOOGLE_CLIENT_SECRET` на сервере (#336), экран кабинета (#333, #354) выкачаны: по docs/STATUS.md и состоянию сервера; в репозитории видно только, что код есть |
| 14 | Сквозное подключение на живом аккаунте | не проверено | Форматы ответов Google на живом аккаунте не проверялись (docs/oauth-google.md). Перед видео пройти подключение целиком аккаунтом владельца |
| 15 | Что показывает кабинет по данным Google | риск | Код читает список сайтов Search Console, список ресурсов GA4 с потоками данных и проверяет живость токена. Показатели (показы, клики, сеансы) кабинет выводит клиенту в «Обзоре» и в «Аналитике» (вкладка «Обзор», система Google; до меню решения 134 это было «Здоровье сайта», решение 110, PR #485, сборщик `app/echo_api/google_metrics.py`); на живом аккаунте форматы ответов Google еще не проверены. Проверяющий Google может счесть право избыточным, см. раздел 2 и риски в разделе 3 |
| 16 | Язык кабинета | риск | Только русский (`web/index.html`, `lang="ru"`, переключателя языка нет). Видео на английском требует субтитров или озвучки, см. раздел 3 |
| 17 | Перевод в In production | владелец | Раздел Audience, см. раздел 5. До одобрения клиент видит экран «приложение не проверено», а новых пользователей может быть не больше 100 за всю жизнь проекта (https://support.google.com/cloud/answer/7454865; сверить в консоли). Это принято решением владельца, запись: docs/DECISIONS.md, решение 108. Источник про Audience: https://support.google.com/cloud/answer/15549945 |

## 2. Обоснование прав

Методы API собраны в таблицу по `app/echo_api/google_api.py` и `google_routes.py` (15.12.2026). Методы `gsc_totals` и `ga4_totals` с PR #485 (решение 110) вызывает сборщик `app/echo_api/google_metrics.py` из `token_health.main` (таймер `echo-token-health`, раз в сутки в 06:30 по Москве), числа выводятся в «Обзоре» и в «Аналитике» (команде также в «Здоровье сайта»). Оговорка решения 110: форматы ответов Search Console и GA4 на живом аккаунте не проверены (сборщик проверен подменами), а без ключей приложения Google на сервере (#336) он ничего не собирает.

| Право | Метод API | Где вызывается | Функция кабинета |
|---|---|---|---|
| `webmasters.readonly` | Search Console API `sites.list` (`GET https://www.googleapis.com/webmasters/v3/sites`) | `POST /api/connections/google/discover` и ежедневная проверка живости токена (`token_health`, самый дешевый запрос) | Показать клиенту сайты, к которым у него есть доступ в Search Console, предложить подходящий сайту клиента и сохранить выбор |
| `webmasters.readonly` | Search Console API `searchanalytics.query` (`POST .../sites/{siteUrl}/searchAnalytics/query`): показы, клики, CTR, позиция | `gsc_totals`: вызывает сборщик `google_metrics.py` раз в сутки (`token_health.main`); `gsc_generative_totals`: тот же метод с параметром тела `scope=generativeAi` (показы, клики и CTR генеративного поиска Google, без позиции и без разреза по запросам), тот же сборщик, раз в сутки, отдельное число, с общими показателями не складывается (Issue #605, решение 140); `gsc_page_totals`: тот же метод с фильтром по одной странице, сборщик `article_results.py` (Issue #453, решение 126); `gsc_daily` и `gsc_generative_daily`: тот же метод с `dimensions=["date"]` (разрез только по дате, без запросов и страниц), вызывает задание `metric_days.py` раз в сутки (`token_health.main`) только за дни, которых не хватает (Issue #643, решение 148); `gsc_pages`: тот же метод с `dimensions=["page"]` и фильтром `page` по выражению из адресов вышедших статей клиента (до 25 адресов в запросе, без запросов поиска), `gsc_site_by_page`: тот же метод без разреза с `aggregationType=byPage` (итог сайта на той же основе для доли), задание `article_contribution.py` раз в сутки (`token_health.main`) только при сдвиге периода или смене набора статей (Issue #604, решение 864); те же два вызова за один день, задание `article_days.py` в том же запуске, только за дни, которых не хватает или у которых сменился набор статей (свои даты в «Аналитике», остаток Issue 865) | Показатели поиска Google в «Обзоре» и в «Аналитике» (вкладка «Обзор», система Google) за 28 дней, по каждой вышедшей статье за 7 и 28 дней до и после выхода, и за периоды 28 дней, 90 дней и «с начала сотрудничества» из чисел по дням; показы и клики страниц статей Echo AI и их доля в итоге сайта по страницам за те же периоды и за выбранные клиентом даты (сумма дней); все с источником, датой и статусом |
| `webmasters.readonly` | Search Console API URL Inspection (`POST https://searchconsole.googleapis.com/v1/urlInspection/index:inspect`) и `searchanalytics.query` с `dimensions=["page"]` без фильтра | `gsc_inspect`, `gsc_all_pages`: задание `page_watch.py` раз в сутки (`token_health.main`) только у проектов, где владелец сам включил проверку страниц (решение 1344); до 1800 адресов карты сайта за проход; поисковые фразы не читаются | Какие страницы сайта есть в поиске Google, список страниц для исправления, запрет новых статей при малой доле. Состояние, показы и клики страниц хранятся, пока проверка включена и Google подключен |
| `analytics.readonly` | Analytics Admin API `accountSummaries.list` (`GET https://analyticsadmin.googleapis.com/v1beta/accountSummaries`) | discover и проверка живости токена | Показать ресурсы GA4 клиента, предложить подходящий по адресу сайта, сохранить выбор |
| `analytics.readonly` | Analytics Admin API `properties.dataStreams.list` (`GET .../v1beta/properties/{id}/dataStreams`): адрес сайта и идентификатор G-... потока | discover (до 20 ресурсов, чтобы сопоставить поток с сайтом клиента) | Выбрать нужный ресурс GA4 по адресу сайта, а не по номеру |
| `analytics.readonly` | Analytics Data API `runReport` (`POST https://analyticsdata.googleapis.com/v1beta/properties/{id}:runReport`): сеансы и пользователи | `ga4_totals`: вызывает сборщик `google_metrics.py` раз в сутки (`token_health.main`); `ga4_daily`: тот же `runReport` с измерением `date` (без других измерений), задание `metric_days.py` раз в сутки только за недостающие дни (Issue #643, решение 148) | Число сеансов и пользователей в «Аналитике» (вкладка «Обзор», система Google) за 28 дней и сеансы за периоды 28, 90 дней и «с начала» |

Почему меньшего права нет. У обоих сервисов `readonly` уже минимальное право: у Search Console нет более узкого права на чтение списка сайтов и поисковой статистики (есть только `webmasters.readonly` и `webmasters`, запись), у GA4 для Admin API (`accountSummaries`, `dataStreams`) и Data API (`runReport`) чтения нужно `analytics.readonly` (более узких прав на отдельные ресурсы нет). Права записи, `openid`, `email`, `profile` не запрашиваются; запросы идут только чтением (тест `app/tests/test_google_whitelist.py` падает на любом другом методе).

Английский текст для формы (поле «Justification» / «How will the scopes be used», один блок на право):

```text
Scope: https://www.googleapis.com/auth/webmasters.readonly

Echo AI (https://echo-ai.tech) is an SEO and GEO service for small and medium businesses. The customer signs in to the Echo AI dashboard (https://app.echo-ai.tech), clicks "Connect Google" and grants read-only access to their own Search Console data. Echo AI uses it for two things:
1. It calls the Search Console API sites.list method to show the customer the sites they have access to, suggests the site that matches the customer's own website and stores the customer's choice of one site.
2. For the selected site only, it reads search performance (searchAnalytics.query: impressions, clicks, CTR, average position, aggregated for a date range) so the dashboard can show the customer how their site performs in Google Search, with the source and date of each number. The same method, filtered to a single page, reads the performance of each article page that Echo AI published on the customer's own site (the same four metrics for the 7 and 28 days before and after publication), so the customer sees how each page is doing; page-level figures are stored until the customer disconnects Google, never combined with other users' data and never used for anything else. The same method, grouped by page and filtered to the addresses of the article pages that Echo AI published on the customer's site (up to 25 pages per request), reads impressions and clicks of these pages for the last 28 days, the last 90 days and since the start of the service; the site total grouped by page (aggregationType byPage) is read only to show what share of the site's page impressions and clicks these articles bring. Search queries are never read. (Collected once a day over a 28-day window and shown on the dashboard's site health page: Search Console numbers end three days before today.)
Echo AI never changes anything in the customer's Search Console: it does not add, remove or modify sites, sitemaps or users. The data is shown only to the customer's own team in the Echo AI dashboard (members of the customer account; Echo AI support can see only the connection status, the granted scopes and the selected site or property, never the data returned by Google APIs) and is not shared with anyone. No narrower scope exists: webmasters.readonly is the least-privileged scope that allows listing sites and reading search analytics; the only other Search Console scope is the read-write https://www.googleapis.com/auth/webmasters.
```

```text
Scope: https://www.googleapis.com/auth/analytics.readonly

Echo AI (https://echo-ai.tech) is an SEO and GEO service for small and medium businesses. The customer signs in to the Echo AI dashboard (https://app.echo-ai.tech), clicks "Connect Google" and grants read-only access to their own Search Console and Google Analytics 4 data in one consent (connecting Google is optional; only a Google Analytics 4 property already installed on the customer's website is read, Echo AI never creates one). Echo AI uses it for two things:
1. It calls the Google Analytics Admin API accountSummaries.list and properties.dataStreams.list methods to show the customer the GA4 properties they can access, matches a property to the customer's website by the web data stream address, and stores the customer's choice of one property.
2. For the selected property only, it reads aggregate traffic numbers (Google Analytics Data API runReport: sessions and users for a date range) so the dashboard can show the customer how many visits their site gets, with the source and date of each number. (Collected once a day over a 28-day window and shown on the dashboard's site health page: GA4 numbers end yesterday.)
Echo AI never changes anything in the customer's Google Analytics account and does not read personal data of the customer's visitors: only aggregated numbers. The data is shown only to the customer's own team in the Echo AI dashboard (members of the customer account; Echo AI support can see only the connection status, the granted scopes and the selected site or property, never the data returned by Google APIs) and is not shared with anyone. No narrower scope exists: analytics.readonly is the least-privileged scope that allows listing GA4 properties and data streams and running reports; the other Analytics scopes grant write access or cover user management, account provisioning or user deletion, and none is narrower for reading properties and reports.
```

Русский текст (для владельца и юриста):

```text
webmasters.readonly: клиент входит в кабинет Echo AI, нажимает «Подключить Google» и дает доступ только на чтение к своему Search Console. Мы вызываем sites.list, чтобы показать клиенту его сайты, предложить подходящий его сайту и сохранить выбор. Для выбранного сайта раз в сутки читаем показатели поиска (searchAnalytics.query: показы, клики, CTR, позиция) и показываем их клиенту в «Обзоре» и в «Аналитике» с источником и датой. Тем же методом с разрезом по странице и фильтром по адресам наших статей (до 25 адресов в запросе) читаем показы и клики этих страниц за 28, 90 дней и с начала работы, а итог сайта по страницам (aggregationType byPage) только для доли статей; поисковые фразы не читаем. Если владелец проекта сам включил проверку страниц, раз в сутки через URL Inspection читаем состояние каждого адреса его карты сайта и показы и клики страниц, чтобы показать, каких страниц нет в поиске. Ничего в Search Console не меняем. Меньшего права нет: webmasters.readonly минимально для списка сайтов и статистики, второе право, webmasters, дает запись.

analytics.readonly: то же для GA4. Вызываем accountSummaries.list и properties.dataStreams.list, чтобы показать ресурсы клиента и сопоставить ресурс с сайтом по адресу потока данных, сохраняем выбор. Для выбранного ресурса раз в сутки читаем сеансы и пользователей (runReport) и показываем клиенту в «Аналитике». Ничего в аккаунте не меняем, данные посетителей клиента не читаем: только агрегаты. Меньшего права нет: другие права Analytics дают изменение или управление пользователями.
```

Оговорка. Чтение показателей (пункт 2) подключено к экрану с PR #485 (решение 110), но форматы ответов Google на живом аккаунте не проверены (#336), а без ключей приложения на сервере сборщик ничего не собирает. Перед подачей владельцу проверить на живом аккаунте, что «Аналитика» (вкладка «Обзор», система Google) в видео показывает числа, иначе в видео будет только список и выбор, а обоснование заявит больше. Правило решения 100: на проверку подаются права, функция которых показана в видео.

### Дополнение: добавление сайта за клиента (Issue #357)
Если заявка подается вместе с `ECHO_GOOGLE_SITE_ADD` (docs/oauth-google.md, «Добавление сайта за клиента»), прав четыре: к чтению GA4 и Search Console добавляются два, а фраза «never changes anything in the customer's Search Console» выше становится неверной и заменяется.

```
Scope: https://www.googleapis.com/auth/webmasters
Echo AI adds the customer's own website to the customer's Search Console (sites.add) when it is not there yet, after the customer pressed a button that says so. The same scope covers reading performance data. Echo AI never deletes sites, sitemaps or users. webmasters.readonly is not enough because it cannot add a site.

Scope: https://www.googleapis.com/auth/siteverification.verify_only
Echo AI requests a META verification token, places it on the customer's website and asks Google to verify the site. We use verify_only, not the full siteverification scope, because we never read, change or remove site owners.
```

В видео добавить: слова у кнопки, экран согласия с новыми правами, карточку «Сайт в Google» и сайт, появившийся в Search Console.

## 3. Сценарий видео

Язык кабинета русский, английского интерфейса нет (`web/index.html` `lang="ru"`, переключателя нет, подтверждено по коду 15.12.2026). Google требует видео на английском, поэтому записываем так.
- Экран согласия Google на английском: аккаунт Google для записи переключить на English (United States) в настройках аккаунта Google (https://myaccount.google.com/language), тогда согласие, имена прав и кнопки на английском сами.
- Кабинет Echo AI остается русским: все русские надписи сопровождать английскими субтитрами (или закадровым голосом на английском) и показывать курсором. Если записывать с английским голосом, то субтитры тоже английские.
- Google требует на английском процесс согласия, а не весь интерфейс, поэтому риск ниже, чем при полностью английском требовании; все же проверяющий может отклонить видео, где интерфейс приложения не на английском, даже с субтитрами. Если откажет, запасной путь: английская надпись-подпись в кадре на каждом экране и повторная запись, а при отказе по языку добавить английский вариант кабинета (отдельная задача, оценить после первого ответа Google). Заранее его не делаем.

Подготовка владельцем:
- Выбрать аккаунт Google, у которого есть Search Console (echo-ai.tech подтвержден) и ресурс GA4 для echo-ai.tech: наличия ресурса GA4 в репозитории нет, нужно сверить (нет данных). Если ресурса нет, ставить ли счетчик GA4 на echo-ai.tech ради показа, решает владелец: по решению 802 новый счетчик по умолчанию не ставим; без ресурса шаг 7 покажет пустой список, и проверка `analytics.readonly` под вопросом (см. «Связь с решениями 802 и 1044» выше).
- В кабинете `https://app.echo-ai.tech` быть владельцем клиента «Echo AI» с сайтом echo-ai.tech (подключение Google делает только владелец клиента).
- Перед записью: Google не подключен (или нажать «Отключить» в настройках), чтобы согласие показалось с нуля. Если до этого выдано согласие этому приложению, отозвать на https://myaccount.google.com/permissions.
- Окно браузера широкое, адресная строка видна на всех шагах; закрыть чужие вкладки и закладки.

Шаги (английский текст читать вслух или давать субтитрами):

1. Home page. Open https://echo-ai.tech. Say: "This is the home page of Echo AI, an SEO and GEO service. The privacy policy is linked in the footer." Прокрутить вниз, нажать «Политика конфиденциальности» (Privacy policy), показать раздел о данных Google (когда он опубликован, раздел 4) и фразу о Limited Use.
2. Sign in. Open https://app.echo-ai.tech, войти почтой или Яндекс ID. Say: "The customer signs in to the Echo AI dashboard with an email code or Yandex ID. Google is not used for sign-in."
3. Start connecting. Открыть «Подключения» (Connections) и шаг «Google» (https://app.echo-ai.tech/connect?step=google). Показать блок «Дополнительно: Google Analytics 4 (GA4)» и раскрыть «Почему GA4 подключен не у всех». Затем нажать «Подключить Google». Say: "Connecting Google is optional. The dashboard asks for read-only Search Console and read-only Google Analytics access together, and reads Google Analytics only if the customer already has it on the website."
4. Consent screen. На странице accounts.google.com остановиться на 10 секунд так, чтобы целиком читался адрес с `client_id=...` в адресной строке (если не помещается, раскрыть адрес или навести курсор; на видео должен читаться полный client_id), показать имя приложения «Echo AI», выбор аккаунта, список прав: "See and download your Google Search Console data" (или как Google называет `webmasters.readonly` на момент записи) и "See and download your Google Analytics data". Say: "The app name is Echo AI. The consent screen asks for two read-only permissions. I allow both." Поставить галочки на оба права (если Google показывает их отдельно) и нажать Continue / Allow.
5. Back in the dashboard. После возврата показать «Google подключен» и выданные права. Say: "Access is granted, the customer is back in the dashboard. Only read access was requested."
6. Search Console in use. Шаг выбора: показать список сайтов Search Console, подсказку подходящего сайта `sc-domain:echo-ai.tech` и выбрать его. Say: "Echo AI calls the Search Console API to list the sites the customer can access, suggests the one that matches the customer's website, and saves the customer's choice. This is the use of webmasters.readonly."
7. GA4 in use. В блоке «Дополнительно» показать список ресурсов GA4 и подсказку по адресу потока данных: подходящий ресурс выбран заранее. Say: "Echo AI calls the Analytics Admin API to list the GA4 properties, matches one to the website by the web stream address, and saves the choice. This is the use of analytics.readonly."
8. Reports (только если сборщик чисел уже собрал данные на живом аккаунте, #336; числа появляются после ближайшего суточного сбора). Открыть «Аналитику», вкладку «Обзор», систему «Google» с показателями Search Console и GA4. Say: "For the selected site and property, the dashboard shows search impressions and clicks and sessions and users, read only." Если чисел на экране еще нет, этот текст не говорить, а сказать: "Numbers are collected once a day; the first collection for this account has not run yet, so the analytics page shows 'no data'." В обоснованиях раздела 2 чтение показателей описано как работающее (решение 110), поэтому без чисел в видео решите с владельцем, подавать ли заявку (решение 100).
9. Disconnect and revocation. В настройках раскрыть раздел «Яндекс и Google», карточка «Google: Search Console и GA4», нажать «Отключить Google» и подтвердить «Да, отключить». Say: "The customer can disconnect at any time. Echo AI deletes the stored tokens, the selected site and property and the collected Google numbers, and revokes the access at Google." Показать сообщение об отзыве и страницу https://myaccount.google.com/permissions, где приложения Echo AI больше нет.

Длительность 3-5 минут, без резких склеек; выложить на YouTube с доступом Unlisted и вставить ссылку в форму. Название видео: «Echo AI OAuth verification demo».

## 4. Черновик раздела политики конфиденциальности о данных Google

Черновик для юриста (#16): текст ничего не обещает сверх того, что делает код 15.12.2026. Публикует на сайте (`privacyPage` в `site/lib/pages.mjs`) отдельная задача после проверки юристом. Каждое утверждение сверено с кодом: `connections.py` (хранение, отзыв), `crypto.py` (AES-256-GCM), `google_oauth.py` (права), `google_routes.py` (отключение), `token_health.py` (проверка живости), решения 100 и 103. Скобки `[...]` - решения юриста или владельца.

Текст верен, пока `ECHO_GOOGLE_SITE_ADD` выключен. Перед включением заменить в обоих языках (решение 1472): «доступ только на чтение» и перечень прав. Замена для юриста:

```text
Мы читаем данные Search Console и Google Analytics 4. Если вашего сайта в Search Console нет и вы согласились у кнопки подключения, мы подтвердим сайт и добавим его в ваш Search Console, для этого поставим на сайт код подтверждения или дадим его вам. Другие сайты, пользователей и настройки мы не меняем и ничего не удаляем. Права для этого: https://www.googleapis.com/auth/webmasters и https://www.googleapis.com/auth/siteverification.verify_only. После отключения Google добавленный сайт и код остаются у вас.

We read your Search Console and Google Analytics 4 data. If your website is not in your Search Console and you agreed next to the connect button, we verify the website and add it to your Search Console; to do this we place a verification tag on the website or give it to you. We do not change other sites, users or settings and delete nothing. Scopes used for this: https://www.googleapis.com/auth/webmasters and https://www.googleapis.com/auth/siteverification.verify_only. After you disconnect Google, the added site and the tag stay with you.
```

Русский текст:

```text
Данные Google (Search Console и Google Analytics 4)

Черновик для юриста (#16). Редакция от [дата].

Подключение Google необязательно: работа с Echo AI начинается и без него. Если вы подключили Google, мы получаем доступ только на чтение к вашим данным Search Console и Google Analytics 4. Вход в кабинет через Google мы не делаем и не запрашиваем ваше имя, почту и профиль Google.

Какие права мы запрашиваем: https://www.googleapis.com/auth/webmasters.readonly (чтение данных Search Console) и https://www.googleapis.com/auth/analytics.readonly (чтение данных Google Analytics). Оба права мы запрашиваем одним согласием при подключении Google; читаем только уже установленный на вашем сайте счетчик GA4, новый не создаем [формулировку проверяет юрист]. Вы можете выдать одно из прав.

Какие данные мы получаем и храним:
- токен доступа и токен обновления, выданные Google, список выданных прав, срок действия токена и состояние подключения (работает, нужно действие, отключено), результат и время ежедневной проверки подключения;
- ваш выбор: адрес сайта в Search Console и номер ресурса GA4, которые вы выбрали для своего сайта или которые мы нашли по его адресу и сохранили за вас.
Список ваших сайтов Search Console и ресурсов GA4 мы читаем, чтобы найти подходящие вашему сайту или дать вам выбрать, и не сохраняем. Мы сохраняем итоги за последние 28 дней по выбранному вами сайту Search Console (показы, клики, доля кликов, средняя позиция) и по выбранному ресурсу GA4 (сеансы, пользователи): одна запись на источник, новые числа заменяют прежние. Кроме того, по каждой статье, которую мы опубликовали на вашем сайте, мы сохраняем те же четыре показателя этой страницы Search Console за 7 и 28 дней до выхода статьи и после выхода: отрезок записывается один раз, когда закончился, и не меняется. Если вы сами включили проверку страниц, мы сохраняем по каждому адресу вашей карты сайта состояние в индексе Google, показы, клики и среднюю позицию за 28 дней и прежние 28; выключите проверку, и эти данные сотрутся. Без проверки данных страниц, которые не опубликованы через Echo AI, мы не сохраняем. Данных отдельных посетителей и поисковых запросов мы не сохраняем никогда. Числа хранятся, пока Google подключен, и стираются при отключении Google. [Формулировку срока и копий проверяет юрист.]

Зачем: показать вам, какие сайт и ресурс подключены, и [показывать вам показатели вашего сайта и каждой статьи, опубликованной через Echo AI, до и после выхода, с указанием источника и даты]. Мы не делаем из этого выводов о причинах. Если вы включили проверку страниц, по ее данным мы еще показываем вам список страниц, которые стоит исправить, а если вы включили и запрет новых статей, не выпускаем новые статьи, пока доля страниц в индексе Google ниже порога. Больше ни для чего данные Google мы не используем.

Где и как хранится: на сервере в России. Токены хранятся в зашифрованном виде (AES-256-GCM); ключ шифрования лежит отдельно от базы и не входит в ее резервные копии. Токен привязан к вашему клиенту: токен одного клиента не используется для другого. Резервные копии базы шифруются.

Срок: пока подключение действует; числа по статье хранятся, пока подключение действует и статья есть в кабинете, и стираются при отключении Google и вместе с удалением публикации или данных клиента. Если Google отклонил токен или нужно переподключиться, подключение остается в состоянии «нужно действие», токены хранятся до того, как вы отключите Google или удалите данные. [Резервные копии базы, где есть зашифрованные токены, хранятся до 56 дней (docs/BACKUP.md, «Хранение»), на сервере три последние; формулировку срока дает юрист.]

Как отключить и удалить: в кабинете, «Настройки», раздел «Яндекс и Google», карточка «Google: Search Console и GA4», кнопка «Отключить Google» и подтверждение «Да, отключить». Токены, выбранные сайт и ресурс и собранные числа Google (Search Console и GA4, в том числе по статьям) стираются у нас сразу, и мы отзываем доступ у Google. Если Google не подтвердил отзыв, кабинет подскажет проверить доступы в вашем аккаунте; наши данные Google при этом уже стерты. Отозвать доступ можно и самому: https://myaccount.google.com/permissions. Удаление аккаунта и данных: заявкой в кабинете или письмом на [адрес]; [срок исполнения]. 

Передача: данные Google мы никому не передаем, не продаем, не используем для рекламы и не передаем поставщикам моделей и нейросетей, не используем для обучения моделей. [Исключения по закону: формулировка юриста.] Люди (сотрудники Echo AI) не читают данные Google, полученные от вас, кроме случаев, когда: вы дали на это согласие по конкретным данным; это нужно для безопасности (расследование сбоя или злоупотребления); этого требует закон; данные агрегированы и обезличены для внутренних операций. Режим «поддержка» работает только на чтение, не требует вашего согласия на данные Google, потому что показывает сотруднику лишь состояние подключения, выданные права и выбранные вами сайт и ресурс; ответов Google API (списков сайтов, ресурсов, показателей) он не показывает; причина входа и каждый запрос записываются в журнал. [Формулировка юриста.]

Соответствие правилам Google: использование и передача Echo AI информации, полученной от Google API, соответствует Политике в отношении пользовательских данных в сервисах Google API (Google API Services User Data Policy), включая требования Limited Use (https://developers.google.com/terms/api-services-user-data-policy).
```

English text:

```text
Google user data (Search Console and Google Analytics 4)

Draft for legal review (#16). Version of [date].

Connecting Google is optional: Echo AI works without it. If you connect Google, we get read-only access to your Search Console and Google Analytics 4 data. We do not offer sign-in with Google and do not request your Google name, email or profile.

Scopes we request: https://www.googleapis.com/auth/webmasters.readonly (read Search Console data) and https://www.googleapis.com/auth/analytics.readonly (read Google Analytics data). We request both scopes in one consent when you connect Google; we read only a GA4 property already installed on your website and never create one [wording to be checked by the lawyer]. You may grant either one.

Data we receive and store:
- the access token and refresh token issued by Google, the list of granted scopes, the token expiry and the connection state (working, action required, disconnected), and the result and time of the daily connection check;
- your choice: the Search Console site and the GA4 property you selected for your website, or the ones we matched to its address and saved for you.
We read the list of your Search Console sites and GA4 properties to match them to your website or let you pick the right ones, and we do not store that list. We store only the totals for the last 28 days for the Search Console site you selected (impressions, clicks, click-through rate, average position) and for the GA4 property you selected (sessions, users): one record per source, new numbers replace the previous ones, with no data about individual visitors or queries. The numbers are kept while Google is connected and are erased when you disconnect Google. [Wording of the retention period and backups by the lawyer.]

Why: to show you which site and property are connected and [to show you your site's metrics with the source and date]. We use Google data for nothing else.

Where and how it is stored: on a server in Russia. Tokens are stored encrypted (AES-256-GCM); the encryption key is kept separately from the database and is not part of its backups. A token is bound to your customer account: one customer's token is never used for another customer. Database backups are encrypted.

Retention: while the connection exists. If Google rejects a token or you need to reconnect, the connection stays in the "action required" state and the tokens are kept until you disconnect Google or delete your data. [Backups containing encrypted tokens are kept for up to 56 days (docs/BACKUP.md), the last three on the server; wording by the lawyer.]

How to disconnect and delete: in the dashboard, Settings, the "Яндекс и Google" (Yandex and Google) section, the "Google: Search Console and GA4" card, the "Отключить Google" (Disconnect Google) button and the "Да, отключить" (Yes, disconnect) confirmation. We immediately erase the tokens, the selected site and property and the Google numbers we collected (Search Console and GA4), and revoke the access at Google. If Google does not confirm the revocation, the dashboard tells you to check the access in your Google account; our Google data is already erased by then. You can also revoke access yourself at https://myaccount.google.com/permissions. To delete your account and data, send a request in the dashboard or write to [address]; [response time].

Sharing: we do not share or sell Google user data, do not use it for advertising, do not give it to AI model providers and do not use it to develop, improve or train AI or machine learning models. [Legal exceptions: wording by the lawyer.] Echo AI staff do not read Google user data obtained from you, except: with your consent for specific data; where needed for security purposes (for example, investigating a failure or abuse); to comply with applicable law; or where the data is aggregated and anonymised for internal operations. Support mode is read-only and shows staff only the connection state, the granted scopes and the site and property you selected; it does not show anything returned by Google APIs (site lists, property lists, metrics); the reason for entering and every request are logged. [Wording by the lawyer.]

Compliance: Echo AI's use and transfer to any other app of information received from Google APIs will adhere to the Google API Services User Data Policy (https://developers.google.com/terms/api-services-user-data-policy), including the Limited Use requirements.
```

Что сверить юристу и владельцу (в код не заложено или решения нет):
- Срок хранения копий с зашифрованными токенами: до 56 дней (docs/BACKUP.md, `BACKUP_RETENTION_DAYS`), три последние на сервере; формулировку проверить юристу.
- Автоматического удаления токена по сроку нет: токен стирается кнопкой «Отключить»; исполнение заявки на удаление данных клиента кодом не сделано (решение 100, пункт 5: PR #307 исполнения не содержит), делается вручную владельцем. Не писать в политике срок и автоматизм, которых нет.
- Выбранные сайт и ресурс и числа Google после «Отключить» стираются в той же транзакции, что и токены (Issue #502, `connections.revoke`); копии базы с этими данными живут по сроку резервных копий (см. выше).
- «Данные Google не передаем поставщикам моделей» опирается на решение 100, пункт 7 («до решения юриста #16»): это ограничение сейчас, юрист подтверждает его как постоянное.
- Сервер в России: так сказано в действующей политике сайта; сверить с фактическим местом хранения.
- При смене аккаунта Google прежнее согласие остается в старом аккаунте Google (код не хранит личность Google, решение 100): совет в кабинете отозвать доступ; в политику добавить не нужно, но юристу знать.

## 5. Что делает владелец лично (решение 56)

Пути в консоли Google Cloud (Google Auth Platform) сверять на месте: названия разделов и кнопок меняются. Claude в кабинеты не входит. Проект `echo-ai-517121`.

1. Перед началом: убедиться, что на сервере приложение запрашивает оба права (пункт 12 чек-листа), политика с разделом о данных Google опубликована на `https://echo-ai.tech/politika-konfidencialnosti/` после юриста (#16), реквизиты оператора заполнены (пункт 4).
2. Branding: https://console.cloud.google.com/auth/branding?project=echo-ai-517121. Имя «Echo AI», почта поддержки, логотип (пункт 8), главная `https://echo-ai.tech/`, политика `https://echo-ai.tech/politika-konfidencialnosti/`, авторизованный домен `echo-ai.tech`, почта разработчика для писем Google. Сохранить.
3. Audience (описание: https://support.google.com/cloud/answer/15549945): https://console.cloud.google.com/auth/audience?project=echo-ai-517121. Тип пользователей External; убедиться, что в сведениях нет лишнего. Кнопка «Publish app» (перевод Testing в In production) по решению владельца 15.12.2026, после пунктов 2 и 4 (Data Access): подтвердить предупреждение. До проверки Google приложение у клиентов покажет «не проверено» (пункт 17 чек-листа).
4. Data Access: https://console.cloud.google.com/auth/scopes?project=echo-ai-517121. Добавить ровно `.../auth/webmasters.readonly` и `.../auth/analytics.readonly`, других прав не оставлять (при включении `ECHO_GOOGLE_SITE_ADD` еще два: `.../auth/webmasters` и `.../auth/siteverification.verify_only`, docs/oauth-google.md, «Добавление сайта за клиента»). Заполнить обоснования для каждого права: тексты из раздела 2 (английские блоки). Сверить, какое право консоль называет чувствительным (решение 100: `webmasters.readonly` не чувствительное, `analytics.readonly` чувствительное).
5. Не менять брендинг во время проверки (Google просит сначала отменить проверку). В форме можно дать до трех ссылок на документацию. Видео: подготовить аккаунт и записать по разделу 3; выложить на YouTube с доступом Unlisted; ссылку держать под рукой для формы.
6. Verification Center: https://console.cloud.google.com/auth/verification?project=echo-ai-517121. Нажать «Prepare for verification» (или аналог), проверить поля брендинга, вставить ссылку на видео и обоснования, ответить на вопросы о домене, прочитать условия и отправить. Срок ответа Google до 10 дней, может быть дольше; письма Google приходят на почту разработчика, на вопросы отвечать в той же переписке.
7. Если Google попросит правку (политика, видео, язык кабинета, показ данных): записать в Issue #359, Claude готовит правки текстов, владелец повторно отправляет.
8. После одобрения: записать дату в docs/oauth-google.md и Issue #359, предупреждение «не проверено» у клиентов исчезнет; убрать фразу о нем со страницы ссылки (`app/echo_api/access_page.py`, решение 1366). Если заявку отклонят и надо быстро убрать GA4, порядок отката в docs/oauth-google.md (`ECHO_GOOGLE_SCOPES=gsc`, `analytics.readonly` убрать из Data Access).

Решение владельца и его последствия записаны в docs/DECISIONS.md, решение 108.

Не делает Claude: вход в консоль и кабинеты, регистрацию, оплату, запись видео, отправку заявки, посещение российских сайтов и автоматизацию их браузером (решение 56).
