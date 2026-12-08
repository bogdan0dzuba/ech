# Что экраны ждут от API

Источник правды: `docs/CABINET.md`, раздел 4. Типы: `src/api/types.ts`. Там, где спецификация не задает форму ответа,
выбрана такая, какая нужна экранам. Серверная часть подтверждает ее или правит типы в том же PR.

| Метод и путь | Экран | Что ждем | Статус в CABINET.md |
|---|---|---|---|
| GET /auth/yandex/start?consent=1 | вход | переход браузера (не fetch) | описан |
| GET /auth/yandex/callback | вход | редирект на ECHO_APP_ORIGIN, при ошибке `?auth_error=<код>` | описан, список кодов не задан |
| POST /auth/logout | выход | 204 или JSON | описан |
| GET /api/me | все | `Me`: user, client, platform_role, membership_role, connections[], site | описан словами, **поля предложены** |
| POST /api/connections/yandex/discover | мастер | `DiscoverResponse`: metrika и webmaster каждый со status ok, none или error | описан словами, **поля предложены** |
| PUT /api/site | мастер | тело `SiteInput`, ответ `Site` | описан, **поля предложены** |
| DELETE /api/connections/yandex | настройки | 204 | описан |
| GET, PUT /api/brief | бриф | `{data, updated_at}`; PUT принимает `{data: {часть полей}}` | описан, **поля предложены** |
| GET /api/articles, GET /api/articles/{id} | статьи | `ArticleSummary[]`, `ArticleDetail` | **не описан** |
| POST /api/articles/{id}/decision | статьи | `{decision: approve | request_revision | reject, comment?}` | **не описан** |

Ошибки: `{"error": "код"}`. 401 на `/api/me` означает «не вошли». Остальные 401 возвращают на экран входа.
Статусы подключения: not_connected, connected, action_required, error, revoked.
Статусы статьи: draft, in_review, approved, scheduled, published, revision_requested, rejected, failed (docs/ARCHITECTURE.md).
