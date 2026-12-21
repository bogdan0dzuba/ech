# Подключение Threads

Владелец проекта подключает аккаунт через OAuth в настройках. Интеграция выключена, пока не заданы параметры приложения и ключи сервера.

## Настройка

В закрытом окружении сервера задаются `THREADS_APP_ID` и `THREADS_APP_SECRET` из раздела Threads приложения Meta. Нужны действующие `TOKEN_ENC_KEY`, `OAUTH_STATE_KEY` и HTTPS-адрес `ECHO_API_ORIGIN`. В настройках приложения Meta зарегистрируйте точный адрес `<ECHO_API_ORIGIN>/api/connections/threads/callback`. Для работы с пользователями без роли в приложении Meta нужны публикация приложения и одобрение разрешений `threads_basic` и `threads_content_publish` через App Review.

## API

| Метод | Путь | Результат |
| --- | --- | --- |
| GET | /api/connections/threads | `available`, `connected`, `status`, `username` |
| POST | /api/connections/threads/start | `url` для перехода в Meta |
| GET | /api/connections/threads/callback | Возврат в `/settings?threads=connected` или `/settings?threads=error` |
| DELETE | /api/connections/threads | 204 после удаления локального токена |

Операции кабинета доступны владельцу выбранного проекта. Статус принимает значения `disconnected`, `connected`, `needs_action`. Имя пользователя пока не сохраняется, поле `username` равно null. Отключение удаляет локальный токен, отзыв разрешения в Meta выполняется в настройках аккаунта Threads. По истечении срока требуется повторное подключение.

## Защита

Подписанное состояние связано с проектом, сессией и cookie, имеет ограниченный срок и погашается один раз. Сервер обменивает код на короткий токен, затем на долгий и проверяет его пользователя и разрешения через debug_token. Токен шифруется с привязкой к проекту и сервису. Журнал содержит только действие и идентификаторы проекта и исполнителя. Подключение Threads не участвует в сборе аналитики.

При эксплуатации сохраняйте отключенное журналирование строки запроса на прокси и сервере. Секреты и токены не должны попадать в журналы.

## Источники Meta

- https://developers.facebook.com/documentation/threads/get-started
- https://developers.facebook.com/documentation/threads/get-started/get-access-tokens-and-permissions
- https://developers.facebook.com/documentation/threads/get-started/long-lived-tokens
- https://developers.facebook.com/documentation/threads/troubleshooting/debug-access-token
