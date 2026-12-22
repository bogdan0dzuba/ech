# Отчеты и оповещения

Назначение: Недельный и месячный отчет, результаты статей и Echo AI, сводки клиентам в Telegram, оповещения команде.
Сервер: `notify/` `notify_routes` `alerts` `weekly_*` `monthly_report*` `echo_results*` `site_report` `team_metrics`
Кабинет: `screens/MonthlyReport*` `screens/monthlyReport*` `screens/Notify*` `screens/notify*` `screens/SiteReport*` `admin/NotifyBot*` `admin/notifyBot*` `admin/TeamAlert*` `admin/Attention*` `admin/attention*`
Документы: `WEEKLY-REPORT.md` `MONTHLY-REPORT.md` `TELEGRAM-NOTIFY.md`
Тесты: `test_notify_*` `test_weekly_*` `test_monthly_report` `test_echo_results` `test_site_report` `test_team_metrics` `test_team_alert_chat`

Входы: `python -m echo_api.notify run` (таймер `echo-notify`), `/api/reports/*`, `/tg/notify`.

Не ломать:
- `alerts` пишет только команде; клиентам оттуда ничего не уходит.
- Отправка сообщений наружу всегда полного уровня приемки.
