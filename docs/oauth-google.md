# Подключение Google клиентом: Search Console и GA4 (OAuth)

Обновлено: 14.12.2026, Claude. Issue #332 (Refs). Решение владельца 14.12.2026: Яндекс и Google на равных, подключение по желанию клиента, не условие начала работы (docs/SEO-INTEGRATIONS.md, раздел 8, пункт 3).

Источники (прочитаны 14.12.2026, на живом аккаунте не проверены, приложения Google у сервиса еще нет):
- OAuth для веб-сервера: https://developers.google.com/identity/protocols/oauth2/web-server
- проверка приложений с чувствительными правами: https://developers.google.com/identity/protocols/oauth2/production-readiness/sensitive-scope-verification
- Search Console, список сайтов: https://developers.google.com/webmaster-tools/v1/sites/list
- GA4 Admin API, список ресурсов: https://developers.google.com/analytics/devguides/config/admin/v1/rest/v1beta/accountSummaries/list

## Это доступ к данным, не вход

Вход в кабинет остается почтой и Яндекс ID (решения 29, 50). Вход через Google не делаем (docs/SEO-INTEGRATIONS.md, раздел 1). Поэтому права `openid`, `email`, `profile` не запрашиваются: кто клиент в Google, мы не знаем и не храним, `provider_uid` подключения пустой. Клиент определяется членством в сессии кабинета, как у подключения Яндекса.

## Решение

| Параметр | Значение |
|---|---|
| Права | `https://www.googleapis.com/auth/webmasters.readonly`, `https://www.googleapis.com/auth/analytics.readonly`, только чтение |
| Неполное согласие | Google показывает права отдельно. Выдано хотя бы одно: подключение рабочее, второй сервис отмечается `not_granted`. Не выдано ни одного: `scopes_missing`, токен не храним |
| Поток | code flow на сервере, `access_type=offline`, `prompt=consent` (нужен refresh-токен), `include_granted_scopes=false` |
| Redirect URI | `https://api.echo-ai.tech/auth/google/callback` |
| state | тот же механизм, что у Яндекса: подпись HMAC, срок 10 минут, привязка к сессии, одноразовый nonce в PostgreSQL; `client_ref` вида `google|<id клиента>`, поэтому state Яндекса не принимается Google и наоборот (тест) |
| Хранение | таблица `connection`, `provider = 'google'`, токены AES-256-GCM с привязкой `client_id|google|поле` (токен Google нельзя подставить в строку Яндекса) |
| Выбор | `site.gsc_site_url` и `site.ga4_property_id` (миграция 0031, только расширяющая) |
| Отключение | токены стираются у нас и отзываются у Google (`oauth2.googleapis.com/revoke`); если Google не подтвердил, кабинет советует проверить доступы в аккаунте Google |
| Выключатель | без `GOOGLE_CLIENT_ID` и `GOOGLE_CLIENT_SECRET` на сервере подключение выключено: `/start` дает 503 `not_configured`, `/api/me` дает `google_available: false`, кабинет кнопку не показывает |

Код: `app/echo_api/google_oauth.py`, `google_api.py`, `google_routes.py`; общее хранилище `connections.py` (параметр `provider`). Тесты: `app/tests/test_google.py`.

## Сопоставление с сайтом клиента

- Search Console: свойство домена `sc-domain:example.ru` подходит к `example.ru` и его поддоменам; адрес-префикс `https://www.example.ru/` подходит к тому же имени без `www`. Сайт без подтвержденных прав (`siteUnverifiedUser`) в список попадает, но не предлагается.
- GA4: ресурс предлагается, если адрес одного из его веб-потоков совпадает с сайтом. Потоки читаются у первых 20 ресурсов; у остальных `streams: null` («не читали», это не «потоков нет»).
- Смена домена сайта снимает выбор: сайт Search Console другого домена и ресурс GA4 прежнего адреса. Свойство домена при переходе на поддомен остается.

## Что еще не сделано (отдельные задачи)

| Что | Почему отдельно |
|---|---|
| Экран кабинета: кнопка Google, выбор сайта и ресурса, отключение | экран подключений меняет открытый PR #306; делать после него |
| Ежедневная проверка живости токенов Google | `token_health` пока проверяет только Яндекс (Google отфильтрован, тест) |
| Сборщики чисел Search Console и GA4 в «Здоровье сайта» и отчеты | нужен новый источник в `site_metric` (миграция проверки) и расписание |
| Доставка ключей приложения на сервер | меняет `ops/echo-ctl` (root-код, две приемки) и workflow ключей |

## Что нужно от владельца (личный доступ, решение 56)

1. Google Cloud: проект Echo AI, включить Search Console API, Google Analytics Admin API и Google Analytics Data API.
2. Экран согласия OAuth: тип External, домен echo-ai.tech, политика конфиденциальности; права из таблицы выше.
3. Клиент OAuth типа Web application с адресом возврата `https://api.echo-ai.tech/auth/google/callback`; ID и секрет положить в GitHub Actions Secrets `GOOGLE_CLIENT_ID` и `GOOGLE_CLIENT_SECRET` (docs/set-secret.md), не в чат.
4. Проверка приложения Google: права `webmasters.readonly` и `analytics.readonly` относятся к чувствительным, без проверки показывается предупреждение и действует лимит пользователей. В режиме Testing refresh-токены живут 7 дней: для клиентов нужен режим In production.
5. Юрист (#16): передача данных о сайте клиента из Google на сервер в России и обратно; Google ID клиента мы не храним.

## Без аналитики работа не останавливается

Подключение Google, как и Яндекса, необязательно. Аудит сайта, исследование, план и статьи работают без него, недостающие источники отмечаются «нет данных». Сводка в Telegram называет Google, если подключение требует действия.
