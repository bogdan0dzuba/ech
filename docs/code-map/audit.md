# Бесплатный аудит

Назначение: Открытый аудит сайта на лендинге, отчет и PDF, заявки и срок их хранения, привязка отчета к кабинету.
Сервер: `audit_*` `admin_leads_routes`
Кабинет: `screens/Audit*` `auditKey*` `admin/Leads.*` `admin/leads.*`
Документы: `AUDIT-PUBLIC.md` `AUDIT-CABINETS.md` `AUDIT-AI.md`
Тесты: `test_audit_*`

Входы: `/public/audit` (без входа), `/api/audit`, таймер `echo-audit-retention`.

Не ломать:
- В отчете только то, что проверено.
- Открытый маршрут: без cookie, CORS только лендинга, лимиты и защита от SSRF.
- Ключ отчета в базе только как sha256; платный режим нейросетей выключен.
