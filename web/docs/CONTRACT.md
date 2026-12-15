# Что экраны ждут от API

Источник правды: `docs/CABINET.md`, раздел 4. Типы: `src/api/types.ts`. Там, где спецификация не задает форму ответа,
выбрана такая, какая нужна экранам. Серверная часть подтверждает ее или правит типы в том же PR.

| Метод и путь | Экран | Что ждем | Статус в CABINET.md |
|---|---|---|---|
| POST /auth/yandex/start, тело `{"consent": true}` | вход | `{"url": "<адрес Яндекса>"}`, кабинет переходит по нему (только https и домены Яндекса) | описан (PR 77) |
| GET /auth/yandex/callback | вход | редирект на ECHO_APP_ORIGIN, при ошибке `?auth_error=<код>`: denied, oauth_failed, signup_closed, disabled | описан (PR 77) |
| GET /auth/methods | вход, настройки | `{"yandex": true, "email": boolean}`; email=false или ошибка сети: форма почты скрыта | решение владельца |
| POST /auth/email/start, тело `{"email", "consent": true}` | вход | `{"sent": true, "resend_after": 60, "expires_in": 900}`; 400 consent_required, 422 bad_email, 404 email_login_disabled, 429 rate_limited (`retry_after`, секунды) | решение владельца |
| POST /auth/email/verify, тело `{"code"}` | вход | `{"ok": true}` и cookie сессии; 400 bad_code (`attempts_left`), 400 code_expired, 403 signup_closed, 403 disabled, 403 use_yandex (super_admin входит только через Яндекс ID), 404 email_login_disabled, 429 rate_limited (и при вводе: 20 неверных попыток на адрес в сутки) | решение владельца |
| POST /api/account/email/start, `/verify` | настройки | то же для привязки почты; verify отдает `{"ok": true, "merged": boolean}`; 409 same_email, 409 merge_needs_support, 403 reauth_required на start (позже 10 минут после входа) | решение владельца |
| POST /api/account/yandex/link | настройки | `{"url"}` Яндекса; возврат на `/settings?linked=yandex[&merged=1]` или `?link_error=denied\|already_linked\|merge_needs_support\|session_expired\|oauth_failed\|disabled`; 409 already_linked, 403 reauth_required | решение владельца |
| POST /auth/logout | выход | 204 или JSON | описан |
| GET /api/me | все | `Me`: `user` (`yandex_login` и `email` могут быть null, `yandex_linked`), `client`, `platform_role`, `membership_role`, `connections[]` (статусы connected, action_required, revoked), `site`, Google: `google_available`, `google_offered` (`["gsc"]`, `["gsc","ga4"]` или `["ga4"]`: что сервер предлагает сейчас, настройка ECHO_GOOGLE_SCOPES; `[]` при недопустимой настройке или без ключей приложения) и `google_capabilities` (`gsc_read`, `ga4_read`, `gsc_write`, `site_verify`, `ga4_edit` по фактически выданным правам, это «право выдано», а не «работает» (для этого `connections[].status`); три последних пока всегда false, ступень 2). Клиент принимает и форму PR 77 (роли внутри user и client) | реализован (PR 77, форма из PR 82) |
| POST /api/connections/yandex/start | настройки, мастер | `{"url"}` Яндекса, возврат на `/?connected=1` или `/?connect_error=denied\|scopes_missing\|session_expired\|storage\|oauth_failed`. Только владелец | PR 82 |
| POST /api/connections/yandex/discover | мастер | `{metrika, webmaster}`, у каждого `status` ok, none, error; `error` это код (token_rejected, unavailable), `items[].suggested` совпадает с сайтом клиента. 409 not_connected, reconnect_needed; 503 yandex_unavailable, storage_unavailable | PR 82 |
| PUT /api/site | мастер | тело `SiteInput`, ответ `Site` | описан, **поля предложены** |
| DELETE /api/connections/yandex | настройки | 204 | описан |
| POST /api/connections/google/start | настройки, мастер | `{"url"}` Google (кабинет переходит только на https и accounts.google.com), возврат на `/?connected=google` или `/?connect_error=denied\|session_expired\|scopes_missing\|storage\|oauth_failed&provider=google`; 503 not_configured (см. `Me.google_available`: кнопка только при `true`) | серверная часть Issue #332, экран Issue #333 |
| POST /api/connections/google/discover | мастер | `{search_console, analytics}`, `status` ok, none, error, not_granted (право предлагали, клиент не дал: можно подключить заново), not_offered (сервер этот сервис сейчас не предлагает, переподключаться незачем: не ошибка и не «нет данных»); сайт Search Console `{site_url, permission, verified, suggested, selected}`, ресурс GA4 `{property_id, name, account, streams, suggested, selected}` (`streams: null` = «не читали»); 409 not_connected, reconnect_needed; 503 google_unavailable | серверная часть Issue #332, экран Issue #333 |
| PUT /api/site/google | мастер | `{gsc_site_url?, ga4_property_id?}`, ответ `Site`; кабинет шлет только изменившееся поле сервиса, который сам видел в списке; 409 no_site, 422 bad_gsc_site, host_mismatch, bad_property | серверная часть Issue #332, экран Issue #333 |
| DELETE /api/connections/google | настройки | `{"google_revoked": boolean}`; не `true` = совет проверить доступы в аккаунте Google; 503 storage_unavailable | серверная часть Issue #332, экран Issue #333 |
| GET, PUT /api/brief | бриф | `{data, updated_at}`; PUT принимает `{data: {часть полей}}` | описан, **поля предложены** |
| GET /api/articles, GET /api/articles/{id} | статьи | `ArticleSummary[]`, `ArticleDetail` | **не описан** |
| POST /api/articles/{id}/decision | статьи | `{decision: approve \| request_revision \| reject, comment?}` | **не описан** |

Ошибки: `{"error": "код"}`. Коды, которые экраны превращают в текст (`src/errors.ts`): owner_only (403, подключение и сайт меняет только владелец, кнопки у `member` скрыты), yandex_unavailable и storage_unavailable (503, статус подключения не менялся), not_connected и reconnect_needed (409), consent_required, busy, oauth_failed, no_client. 401 на `/api/me` означает «не вошли». Остальные 401 возвращают на экран входа.
Статусы подключения: not_connected, connected, action_required, error, revoked.
Статусы статьи: draft, in_review, approved, scheduled, published, revision_requested, rejected, failed, withdrawn (docs/ARCHITECTURE.md; withdrawn: статью сняли в main, решение по ней дает 409 `withdrawn`, пока ее не вернет новый импорт, решение 84).
