# Клиенты и услуга

Назначение: Проекты человека, карточка клиента в админке, приглашения, тариф и пакет, ход работы, отключение сайта, удаление данных.
Сервер: `projects*` `project_handoff_routes` `client_contacts` `client_delete` `client_invite*` `client_overview` `client_progress` `client_rows` `client_slug` `client_stage` `client_stall` `clients_routes` `deletion_*` `domain_move*` `hidden_projects` `package_routes` `service_activation*` `service_package` `sales*` `proposal*` `site_off*` `sites_overview` `team_project`
Кабинет: `screens/Project*` `screens/Package*` `screens/packageText*` `screens/Deletion*` `screens/deletion*` `screens/MySites*` `screens/Team*` `screens/Settings*` `screens/SettingRows*` `screens/Layout*` `screens/Sections*` `screens/AdminNav*` `screens/SiteOff*` `screens/Help*` `help*` `admin/Client*` `admin/client*` `admin/clients/` `admin/Deletion*` `admin/deletion*` `admin/DomainMove*` `admin/LeadsBoard*` `admin/Proposal*` `admin/Sales*` `admin/sales*` `admin/Service*` `admin/SlugCell*` `admin/ManageSettings*`
Документы: `CABINET.md` `HELP.md` `PROJECTS.md` `SERVICE-CABINET.md` `SITE-SERVICE.md` `TEAM.md` `DATA-DELETION.md` `CLIENT-PIPELINE.md` `INTERNAL-CLIENTS.md`
Тесты: `test_projects*` `test_project_handoff` `test_client_*` `test_admin_client*` `test_admin_pause` `test_deletion_*` `test_domain_move` `test_hidden_projects` `test_service_activation` `test_service_default` `test_service_earlier` `test_service_journey` `test_service_package` `test_sales_workspace` `test_proposals` `test_site_off` `test_sites_overview` `test_team_project` `test_merge_rules` `test_turnkey_journey` `test_cabinet_integration` `test_rev427_break` `test_month_override`

Входы: `/api/projects/*`, `/api/me/*`, раздел «Клиенты» админки.

Не ломать:
- Данные проектов и клиентов изолированы: клиент берется из сессии, не из запроса.
- Заявка на удаление сама ничего не удаляет; новая клиентская таблица получает правило в `deletion_rules`.
