# Бесплатный аудит

Назначение: Открытый аудит сайта на лендинге, отчет и PDF, аудит для продаж в админке, заявки и срок их хранения, привязка отчета к кабинету.
Сервер: `audit_*` `lead_mail` `admin_leads_routes` `sales` `sales_routes` `sales_audit` `vk_reader` `admin_sales_audit_routes`
Кабинет: `screens/Audit*` `auditKey*` `admin/Leads*` `admin/LeadCo*` `admin/leads*` `admin/Sale*` `admin/sales*` `admin/AddLead*` `admin/Proposal*` `admin/SiteBot*` `admin/VkKey*`
Документы: `CABINET.md` `AUDIT-PUBLIC.md` `AUDIT-AI.md`
Тесты: `test_audit_*` `test_lead_mail` `test_sales_*` `test_site_bot` `test_vk_reader`

Входы: `/public/audit` (без входа), `/api/audit`, бот `notify/site_bot.py`, таймер `echo-audit-retention`.

Не ломать:
- В отчете только то, что проверено.
- Открытый маршрут: без cookie, CORS только лендинга, лимиты и защита от SSRF.
- Диагностика через бота отвечает только привязанному личному чату сотрудника с разделом «Клиенты».
- Заметки и следующий шаг по заявке зашифрованы, в журнал не пишутся и уходят вместе с заявкой (триггер `erase_audit_lead_history`).
- Оповещение команде о диагностике и заявке не содержит контакта (`audit_alerts.py`).
- Ключ отчета в базе только как sha256; платный режим нейросетей выключен.
