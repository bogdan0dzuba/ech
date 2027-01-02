# Отчеты и оповещения

Назначение: Недельный и месячный отчет, результаты статей и Echo AI, сводки клиентам в Telegram, оповещения команде.
Сервер: `notify/` `notify_routes` `alerts` `alert_channel` `job_health` `tg_target` `api_errors` `client_mail` `weekly_*` `monthly_report*` `echo_results*` `site_report` `team_metrics` `search_updates` `outlook`
Кабинет: `screens/MonthlyReport*` `screens/monthlyReport*` `screens/Notify*` `screens/MailQuestion*` `screens/notify*` `screens/SiteReport*` `admin/NotifyBot*` `admin/notifyBot*` `admin/TeamAlert*` `admin/TopicForm*`
Документы: `CABINET.md` `WEEKLY-REPORT.md` `MONTHLY-REPORT.md` `TELEGRAM-NOTIFY.md`
Тесты: `test_alert_channel` `test_job_health` `test_notify_*` `test_weekly_*` `test_monthly_report` `test_echo_results` `test_outlook` `test_site_report` `test_team_metrics` `test_team_alert_chat` `test_client_mail`

Входы: `python -m echo_api.notify run` (таймер `echo-notify`), `/api/reports/*`, `/tg/notify`.

Не ломать:
- `alerts` пишет только команде; клиентам оттуда ничего не уходит.
- Новая фоновая работа: строка в `job_health.JOBS`, итог каждого прохода через `job_health.sweep` или `Work` в `notify/sender.py`, иначе ее сбоя никто не увидит.
- Сообщение клиенту проверяет `restore_guard.outbound_block`: после восстановления базы ничего не уходит.
- Отправка сообщений наружу всегда полного уровня приемки.
