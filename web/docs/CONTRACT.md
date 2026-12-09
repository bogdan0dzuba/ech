# Что экраны ждут от API

Источник правды: `docs/CABINET.md`, раздел 4. Типы: `src/api/types.ts`. Там, где спецификация не задает форму ответа,
выбрана такая, какая нужна экранам. Серверная часть подтверждает ее или правит типы в том же PR.

| Метод и путь | Экран | Что ждем | Статус в CABINET.md |
|---|---|---|---|
| POST /auth/yandex/start, тело `{"consent": true}` | вход | `{"url": "<адрес Яндекса>"}`, кабинет переходит по нему (только https и домены Яндекса) | описан (PR 77) |
| GET /auth/yandex/callback | вход | редирект на ECHO_APP_ORIGIN, при ошибке `?auth_error=<код>`: denied, oauth_failed, signup_closed, disabled | описан (PR 77) |
| GET /auth/methods | вход, настройки | `{"yandex": true, "email": boolean, "password": boolean}`; email=false или ошибка сети: форма почты скрыта; password=false или поля нет: формы пароля нет (вход по коду как раньше) | решение владельца |
| POST /auth/email/start, тело `{"email", "consent": true, "password"?}` | вход | `{"sent": true, "resend_after": 60, "expires_in": 900}`; 400 consent_required, 422 bad_email, 422 weak_password (пароль от 8 до 128 символов, не совпадает с адресом), 404 email_login_disabled, 429 rate_limited (`retry_after`, секунды). С `password` это регистрация с паролем или восстановление пароля: после верного кода пароль задается (у существующего аккаунта заменяется, остальные сеансы закрываются) | решение владельца |
| POST /auth/email/verify, тело `{"code"}` | вход | `{"ok": true, "password_set": boolean}` и cookie сессии; 400 bad_code (`attempts_left`), 400 code_expired, 403 signup_closed, 403 disabled, 404 email_login_disabled, 429 rate_limited | решение владельца |
| POST /auth/password/login, тело `{"email", "password", "consent": true}` | вход | `{"ok": true}` и cookie сессии; 401 bad_credentials (неверная пара или у аккаунта нет пароля; это не конец сессии, кабинет не сбрасывает вход), 400 consent_required, 403 disabled, 404 email_login_disabled, 429 rate_limited (`retry_after`) | решение владельца |
| POST /api/account/password, тело `{"new_password", "current_password"?}` | настройки | `{"ok": true}`, другие сеансы закрыты, текущий остается; `current_password` шлем, только если пароль уже есть (`has_password`); 400 bad_current_password, 422 weak_password, 409 email_required (сначала привяжите почту), 403 reauth_required (пароля еще нет, а вход был больше 10 минут назад), 429 rate_limited | решение владельца |
| POST /api/account/email/start, `/verify` | настройки | то же для привязки почты; verify отдает `{"ok": true, "merged": boolean}`; 409 same_email, 409 merge_needs_support | решение владельца |
| POST /api/account/yandex/link | настройки | `{"url"}` Яндекса; возврат на `/settings?linked=yandex[&merged=1]` или `?link_error=denied\|already_linked\|merge_needs_support\|session_expired\|oauth_failed\|disabled`; 409 already_linked | решение владельца |
| POST /auth/logout | выход | 204 или JSON | описан |
| GET /api/me | все | `Me`: `user` (`yandex_login` и `email` могут быть null, `yandex_linked`, `has_password`: нет поля = false), `client`, `platform_role`, `membership_role`, `connections[]` (статусы connected, action_required, revoked), `site`. Клиент принимает и форму PR 77 (роли внутри user и client) | реализован (PR 77, форма из PR 82) |
| POST /api/connections/yandex/start | настройки, мастер | `{"url"}` Яндекса, возврат на `/?connected=1` или `/?connect_error=denied\|scopes_missing\|session_expired\|storage\|oauth_failed`. Только владелец | PR 82 |
| POST /api/connections/yandex/discover | мастер | `{metrika, webmaster}`, у каждого `status` ok, none, error; `error` это код (token_rejected, unavailable), `items[].suggested` совпадает с сайтом клиента. 409 not_connected, reconnect_needed; 503 yandex_unavailable, storage_unavailable | PR 82 |
| PUT /api/site | мастер | тело `SiteInput`, ответ `Site` | описан, **поля предложены** |
| DELETE /api/connections/yandex | настройки | 204 | описан |
| GET, PUT /api/brief | бриф | `{data, updated_at}`; PUT принимает `{data: {часть полей}}` | описан, **поля предложены** |
| GET /api/articles, GET /api/articles/{id} | статьи | `ArticleSummary[]`, `ArticleDetail` | **не описан** |
| POST /api/articles/{id}/decision | статьи | `{decision: approve | request_revision | reject, comment?}` | **не описан** |

Ошибки: `{"error": "код"}`. Коды, которые экраны превращают в текст (`src/errors.ts`): owner_only (403, подключение и сайт меняет только владелец, кнопки у `member` скрыты), yandex_unavailable и storage_unavailable (503, статус подключения не менялся), not_connected и reconnect_needed (409), consent_required, busy, oauth_failed, no_client; для почты и пароля: bad_credentials, weak_password, bad_current_password, email_required, reauth_required (`emailErrorText`). 401 на `/api/me` означает «не вошли». Остальные 401 возвращают на экран входа.
Статусы подключения: not_connected, connected, action_required, error, revoked.
Статусы статьи: draft, in_review, approved, scheduled, published, revision_requested, rejected, failed (docs/ARCHITECTURE.md).
