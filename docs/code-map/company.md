# Компания и бриф

Назначение: Бриф клиента, «О компании» с автозаполнением с сайта, анализ бизнеса и сайта, проверка персональных данных.
Сервер: `brief` `company_*` `client_analysis*` `page_capture` `pii` `labels`
Кабинет: `screens/Brief*` `screens/brief*` `screens/Company*` `screens/companyProfile/` `screens/AnalysisSteps*` `analysis.*` `brief*` `companyForm*` `connectPrompts*` `admin/Brief*` 
Документы: `CABINET.md` `COMPANY-PROFILE.md` `ONBOARDING.md`
Тесты: `test_brief*` `test_company_*` `test_eval_company_profile` `test_client_analysis` `test_labels` `test_abroad`

Входы: маршруты брифа в `api_routes`, `company_profile_routes`, `/api/analysis`; в админке `web/src/admin/clients/CompanyProfileAdmin.tsx`.

Не ломать:
- Поля `brief` совпадают с `BRIEF_FIELDS` в `web/src/api/types.ts` и таблицей в `ARCHITECTURE.md`.
- Персональные данные не уходят в репозиторий и во внешние модели (метки `labels`, проверка `pii`, список адресов `test_abroad`).
