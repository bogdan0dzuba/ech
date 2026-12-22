# Карта кода

Собрана скриптом `scripts/code_map.py` из файлов `docs/code-map/`: правь их, потом запусти скрипт.
Найди область задачи, открой ее файл (там входы и что нельзя ломать), читай только названные пути.
Пути сервера от `app/echo_api/`, кабинета от `web/src/`, документов от `docs/`. Звездочка: любое окончание имени.
Общие для всех областей и названы только в «Ядре»: `web/src/api/`, `models.py`; миграции в `app/migrations/`.
Тесты сервера требуют базу: `app/README.md`, раздел «Проверки».

## [Ядро](code-map/core.md)

Запуск API, настройки, база и модели, шифрование, предел запросов, остановка фоновых процессов клиента.

- Сервер: `__init__` `__main__` `main` `api_routes` `config` `database` `models` `crypto` `rewrap` `body_limit` `source_limit` `gateway` `service_hold` `backup_check` `assets/`
- Кабинет: `App*` `main*` `api/` `ui/` `styles*` `admin/v10-business.css` `config*` `errors*` `appVersion*` `VersionWatch*` `change*` `brand*` `saveBlob*` `domain*` `domain/` `generated/` `qr/` `styles/` `test-setup*` `vite-env*`
- Документы: `CABINET.md` `ARCHITECTURE.md` `DATA-INTEGRITY.md` `BACKUP.md` `DESIGN-SYSTEM.md`
- Тесты сервера: `cd app && pytest -q tests/test_body_*.py tests/test_database_cleanup.py tests/test_enc_coverage.py tests/test_health.py tests/test_rate_limit.py tests/test_schema_isolation.py tests/test_migrations_expanding.py tests/test_backup_check.py tests/test_stable_text.py tests/test_service_hold*.py`
- Тесты кабинета: `cd web && npx vitest run src/api/ src/ui/ src/errors*.test.ts* src/VersionWatch*.test.ts* src/domain/ src/qr/`

## [Вход и доступ](code-map/access.md)

Вход (Яндекс ID, почта, пароль, TOTP), сеансы, роли, приглашения по ссылке, режим поддержки, команда админов.

- Сервер: `access` `access_invites` `access_page` `access_providers` `access_routes` `access_site` `access_telegram` `account_*` `auth_*` `email_*` `mail` `mail_check` `mail_templates` `mfa*` `totp*` `passwords` `support*` `team_routes` `work_access` `admin_routes` `admin_invite_mail` `admin_audit_routes`
- Кабинет: `auth/` `screens/Login*` `screens/AccessInvite*` `screens/Account*` `screens/Sessions*` `screens/Email*` `screens/Support*` `accessLink*` `roles*` `admin/Team.*` `admin/Audit*` `admin/Totp*` `admin/totp*` `admin/team*` `admin/Admin*` `admin/reauthText*`
- Документы: `CABINET.md` `ADMIN.md` `ACCOUNT-SWITCH.md` `EMAIL.md` `oauth-yandex.md`
- Тесты сервера: `cd app && pytest -q tests/test_access_*.py tests/test_account_*.py tests/test_login.py tests/test_logout_all.py tests/test_email_login.py tests/test_mail.py tests/test_password_*.py tests/test_admin_totp*.py tests/test_admin_team.py tests/test_admin_audit.py tests/test_support_*.py tests/test_owner_from_code.py tests/test_work_*.py`
- Тесты кабинета: `cd web && npx vitest run src/auth/ src/screens/Login*.test.ts* src/screens/AccessInvite*.test.ts* src/screens/Account*.test.ts* src/screens/Email*.test.ts* src/screens/Support*.test.ts* src/admin/Team.test.ts* src/admin/Audit*.test.ts* src/admin/Totp*.test.ts* src/admin/Admin*.test.ts* src/admin/reauthText*.test.ts*`

## [Клиенты и услуга](code-map/clients.md)

Проекты человека, карточка клиента в админке, приглашения, тариф и пакет, ход работы, отключение сайта, удаление данных.

- Сервер: `projects*` `project_handoff_routes` `client_contacts` `client_delete` `client_invite*` `client_overview` `client_progress` `client_rows` `client_slug` `client_stage` `client_stall` `clients_routes` `deletion_*` `domain_move*` `package_routes` `service_activation*` `service_package` `sales*` `proposal*` `site_off*` `sites_overview` `team_project`
- Кабинет: `screens/Project*` `screens/Package*` `screens/packageText*` `screens/Deletion*` `screens/deletion*` `screens/MySites*` `screens/Team*` `screens/Settings*` `screens/SettingRows*` `screens/Layout*` `screens/Sections*` `screens/AdminNav*` `screens/SiteOff*` `screens/Help*` `help*` `admin/Client*` `admin/client*` `admin/clients/` `admin/Deletion*` `admin/deletion*` `admin/DomainMove*` `admin/LeadsBoard*` `admin/Proposal*` `admin/Sales*` `admin/sales*` `admin/Service*` `admin/SlugCell*`
- Документы: `CABINET.md` `HELP.md` `PROJECTS.md` `SERVICE-CABINET.md` `SITE-SERVICE.md` `TEAM.md` `DATA-DELETION.md` `CLIENT-PIPELINE.md` `INTERNAL-CLIENTS.md`
- Тесты сервера: `cd app && pytest -q tests/test_projects*.py tests/test_project_handoff.py tests/test_client_*.py tests/test_admin_client*.py tests/test_admin_pause.py tests/test_deletion_*.py tests/test_domain_move.py tests/test_service_activation.py tests/test_service_default.py tests/test_service_earlier.py tests/test_service_journey.py tests/test_service_package.py tests/test_sales_workspace.py tests/test_proposals.py tests/test_site_off.py tests/test_sites_overview.py tests/test_team_project.py tests/test_merge_rules.py tests/test_turnkey_journey.py tests/test_cabinet_integration.py tests/test_rev427_break.py tests/test_month_override.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Project*.test.ts* src/screens/Package*.test.ts* src/screens/packageText*.test.ts* src/screens/Deletion*.test.ts* src/screens/MySites*.test.ts* src/screens/Team*.test.ts* src/screens/Settings*.test.ts* src/screens/AdminNav*.test.ts* src/screens/SiteOff*.test.ts* src/screens/Help*.test.ts* src/help*.test.ts* src/admin/Client*.test.ts* src/admin/client*.test.ts* src/admin/clients/ src/admin/Deletion*.test.ts* src/admin/DomainMove*.test.ts* src/admin/Proposal*.test.ts* src/admin/Sales*.test.ts* src/admin/Service*.test.ts*`

## [Подключения](code-map/connections.md)

Доступы клиента к Яндексу, Google, WordPress, репозиторию сайта, Telegram, ВКонтакте и Тильде.

- Сервер: `connections` `yandex_oauth` `yandex_api` `google_oauth` `google_api` `google_routes` `github_app*` `github_oidc` `gh_guard` `repo_*` `admin_repo_routes` `admin_tilda_routes` `tg_*` `vk_*` `webmaster` `webmaster_routes` `resource_match` `token_health` `wp_*`
- Кабинет: `screens/Connect*` `screens/connections-screen*` `screens/Github*` `screens/GoogleAccess*` `screens/GoogleSetup*` `screens/ProviderGuide*` `screens/ReconnectBanner*` `screens/RepoAccess*` `screens/ResourceParts*` `screens/TelegramAccess*` `screens/VkAccess*` `screens/WebmasterVerify*` `screens/WordPressAccess*` `screens/SetupSteps*` `screens/DnsRecordCard*` `screens/CopyForAi*` `screens/Guide*` `screens/Handoff*` `connectReturn*` `connections*` `discoverCache*` `dnsGuide*` `google*` `providers*` `resources*` `repoAccess*` `tgChannel*` `vkChannel*` `wizard*` `setup.*` `guides*` `guides/` `admin/RepoFormat*` `admin/repoFormat*`
- Документы: `CABINET.md` `oauth-google.md` `oauth-yandex.md` `GITHUB-APP.md` `SITE-REPO.md` `TELEGRAM.md` `VK.md` `SEO-INTEGRATIONS.md` `CONNECT-AUTO.md` `CONNECT-HANDOFF.md`
- Тесты сервера: `cd app && pytest -q tests/test_connections.py tests/test_google.py tests/test_google_scopes.py tests/test_google_whitelist.py tests/test_github_app.py tests/test_gh_guard.py tests/test_repo_*.py tests/test_tg_channel.py tests/test_vk_access.py tests/test_webmaster.py tests/test_webmaster_rights.py tests/test_resource_match.py tests/test_token_health.py tests/test_wp_*.py tests/test_yandex_oauth.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Connect*.test.ts* src/screens/GoogleAccess*.test.ts* src/screens/GoogleSetup*.test.ts* src/screens/ReconnectBanner*.test.ts* src/screens/RepoAccess*.test.ts* src/screens/TelegramAccess*.test.ts* src/screens/VkAccess*.test.ts* src/screens/WebmasterVerify*.test.ts* src/screens/WordPressAccess*.test.ts* src/screens/Handoff*.test.ts* src/connectReturn*.test.ts* src/connections*.test.ts* src/discoverCache*.test.ts* src/dnsGuide*.test.ts* src/google*.test.ts* src/providers*.test.ts* src/resources*.test.ts* src/repoAccess*.test.ts* src/wizard*.test.ts* src/setup.test.ts* src/guides*.test.ts* src/admin/RepoFormat*.test.ts*`

## [Числа и сборщики](code-map/numbers.md)

Сбор Метрики, Вебмастера, Google и PageSpeed, история по дням, экраны «Аналитика» и «Здоровье сайта».

- Сервер: `metrika_*` `metric_*` `webmaster_collect` `webmaster_probe` `webmaster_queries` `webmaster_sitemap` `google_metrics` `pagespeed_collect` `first_collect` `fresh_numbers` `collect_budget` `numbers_summary` `analytics_*` `lead_goals*` `traffic_sources*` `insights` `site_health*` `site_pages*` `site_baseline` `admin_baseline_routes` `wm_*` `admin_wm_details_routes`
- Кабинет: `screens/Analytics*` `screens/analytics*` `screens/analytics/` `screens/Home*` `screens/home*` `screens/home/` `screens/SiteHealth*` `screens/siteHealth*` `screens/SitePages*` `screens/sitePages*` `screens/siteSearch*` `screens/siteNext*` `screens/WhatChanged*` `screens/FreshNow*` `screens/LeadGoals*` `screens/results*` `screens/emptyScreens*` `fresh*` `home*` `overview*` `admin/Baseline*` `admin/Webmaster*`
- Документы: `CABINET.md` `ANALYTICS-FILTERS.md` `HOME-RESULTS.md` `WHAT-CHANGED.md`
- Тесты сервера: `cd app && pytest -q tests/test_metrika_*.py tests/test_metric_*.py tests/test_webmaster_collect.py tests/test_webmaster_queries.py tests/test_webmaster_sitemap_api.py tests/test_google_metrics.py tests/test_pagespeed_collect.py tests/test_first_collect.py tests/test_fresh_numbers.py tests/test_yandex_numbers_daily.py tests/test_collect_budget.py tests/test_numbers_summary.py tests/test_analytics_scope.py tests/test_lead_*.py tests/test_traffic_sources.py tests/test_insights.py tests/test_site_health.py tests/test_site_pages.py tests/test_site_baseline.py tests/test_auto_baseline.py tests/test_wm_*.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Analytics*.test.ts* src/screens/analytics*.test.ts* src/screens/analytics/ src/screens/Home*.test.ts* src/screens/home/ src/screens/SiteHealth*.test.ts* src/screens/sitePages*.test.ts* src/screens/siteNext*.test.ts* src/screens/WhatChanged*.test.ts* src/screens/FreshNow*.test.ts* src/screens/LeadGoals*.test.ts* src/screens/results*.test.ts* src/screens/emptyScreens*.test.ts* src/home*.test.ts* src/overview*.test.ts* src/admin/Baseline*.test.ts* src/admin/Webmaster*.test.ts*`

## [Сайт клиента](code-map/site.md)

Проба и диагностика сайта, план оптимизации, безопасная правка, настройка под ключ, блог на поддомене, IndexNow.

- Сервер: `blog*` `domain_info` `domain_names` `indexnow*` `own_sites` `site_blog` `site_check` `site_connections` `site_diagnostics` `site_edit*` `site_index*` `site_links` `admin_site_links_routes` `site_plan*` `page_edit*` `site_probe` `site_setup*` `ai_bots*`
- Кабинет: `screens/Blog*` `screens/QuickSite*` `screens/SiteConnections*` `screens/SiteEdit*` `screens/siteEdit*` `screens/PageEdit*` `pageEdit*` `screens/SitePlan*` `screens/sitePlan*` `screens/SiteSetupCard*` `screens/Found*` `screens/FirstDiagnostics*` `blogConnect*` `blogPlace*` `siteSetup*` `setupTasks*` `found*`
- Документы: `CABINET.md` `SITE-SETUP.md` `CLIENT-BLOG.md` `CONNECT-BLOG.md` `INDEXNOW.md` `AI-BOTS.md` `PAGE-EDIT.md`
- Тесты сервера: `cd app && pytest -q tests/test_blog*.py tests/test_domain_info.py tests/test_indexnow*.py tests/test_own_sites.py tests/test_site_blog.py tests/test_site_check.py tests/test_site_diagnostics.py tests/test_site_domain_lock.py tests/test_site_edit*.py tests/test_site_index.py tests/test_site_links.py tests/test_admin_site_links.py tests/test_site_plan*.py tests/test_page_edit.py tests/test_page_file.py tests/test_site_probe.py tests/test_site_setup*.py tests/test_ai_bots.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Blog*.test.ts* src/screens/SiteEdit*.test.ts* src/screens/PageEdit*.test.ts* src/screens/SitePlan*.test.ts* src/screens/SiteSetupCard*.test.ts* src/screens/Found*.test.ts* src/screens/FirstDiagnostics*.test.ts* src/blogConnect*.test.ts* src/blogPlace*.test.ts* src/setupTasks*.test.ts* src/found*.test.ts*`

## [Компания и бриф](code-map/company.md)

Бриф клиента, «О компании» с автозаполнением с сайта, анализ бизнеса и сайта, проверка персональных данных.

- Сервер: `brief` `company_*` `client_analysis*` `page_capture` `pii`
- Кабинет: `screens/Brief*` `screens/brief*` `screens/Company*` `screens/companyProfile/` `screens/AnalysisSteps*` `analysis.*` `brief*` `companyForm*` `connectPrompts*` `admin/Brief*`
- Документы: `CABINET.md` `COMPANY-PROFILE.md` `ONBOARDING.md`
- Тесты сервера: `cd app && pytest -q tests/test_brief*.py tests/test_company_*.py tests/test_eval_company_profile.py tests/test_client_analysis.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Brief*.test.ts* src/screens/brief*.test.ts* src/screens/Company*.test.ts* src/screens/AnalysisSteps*.test.ts* src/brief*.test.ts* src/companyForm*.test.ts* src/connectPrompts*.test.ts*`

## [Стратегия](code-map/strategy.md)

Набор тем, план месяца и его согласование, калитка выпуска по индексации, вход генерации статей.

- Сервер: `strategy*` `admin_strategy_routes` `topics_input` `generation_input` `query_norm` `index_gate` `admin_index_gate_routes`
- Кабинет: `screens/Strategy*` `screens/strategy*` `screens/PlanMonth*` `screens/planMonth*` `admin/Strategy*`
- Документы: `CABINET.md` `STRATEGY.md` `INDEX-GATE.md` `CONTENT-GENERATION.md`
- Тесты сервера: `cd app && pytest -q tests/test_strategy*.py tests/test_index_gate.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Strategy*.test.ts* src/screens/PlanMonth*.test.ts* src/admin/Strategy*.test.ts*`

## [Статьи](code-map/articles.md)

Статьи в кабинете, согласование, вклад и чтение статей, улучшения, исполнитель авторских статей.

- Сервер: `articles_routes` `article_*` `author_admission` `content_admission` `content_input`
- Кабинет: `screens/Article*` `screens/articles/` `admin/ArticleRules*`
- Документы: `CABINET.md` `CONTENT-QUALITY.md` `CONTENT-GENERATION.md` `AUTHOR-CYCLE.md` `AUTHOR-RUN.md` `CONTENT-REPO.md` `ARTICLE-MEDIA.md`
- Тесты сервера: `cd app && pytest -q tests/test_articles_api.py tests/test_article_*.py tests/test_author_*.py tests/test_content_*.py tests/test_delivery_*.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Article*.test.ts* src/screens/articles/ src/admin/ArticleRules*.test.ts*`

## [Публикация](code-map/publishing.md)

Выпуск согласованных статей на площадки без дублей и пачек, ручная публикация, анонсы, защита после восстановления базы.

- Сервер: `publishing/` `publishers/` `publishing_routes` `publish_*` `publisher_guard_routes` `admin_publication_routes` `manual_routes` `telegram_publisher`
- Кабинет: `screens/Publishing*` `screens/ManualPublishing*` `screens/Published*` `admin/Attention*` `admin/attention*`
- Документы: `CABINET.md` `PUBLISHING.md` `TILDA-PUBLISHER.md` `SITE-REPO.md` `TELEGRAM.md` `WP-STAND.md`
- Тесты сервера: `cd app && pytest -q tests/test_publisher*.py tests/test_publishing_*.py tests/test_publication_attention.py tests/test_publish_connection.py tests/test_manual_publication.py tests/test_announce.py tests/test_crosspost.py tests/test_live_page_*.py tests/test_tilda_*.py tests/test_telegram_publisher.py tests/test_import_removed_*.py tests/test_topic_sets_delivery.py tests/test_site_repo_*.py tests/test_service_publication.py tests/test_vk_channel.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Publishing*.test.ts* src/screens/ManualPublishing*.test.ts* src/screens/Published*.test.ts* src/admin/Attention*.test.ts* src/admin/attention*.test.ts*`

## [Нейросети](code-map/ai.md)

Панель контрольных вопросов, замеры ответов нейросетей, расходы и лимиты, выводы для команды.

- Сервер: `ai_answer` `ai_insights` `ai_keys` `ai_panel*` `ai_probe_*` `ai_providers` `ai_results` `admin_ai_*`
- Кабинет: `screens/AiVisibility*` `screens/aiVisibility*` `admin/AiKeys*` `admin/aiKeys*`
- Документы: `CABINET.md` `AI-VISIBILITY.md` `AI-PROBE-PROVIDERS.md` `AI-PROBE-STORAGE.md` `AI-INSIGHTS.md`
- Тесты сервера: `cd app && pytest -q tests/test_ai_answer.py tests/test_ai_insights.py tests/test_ai_panel*.py tests/test_ai_probe_*.py tests/test_ai_results.py tests/test_admin_ai_*.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/AiVisibility*.test.ts* src/admin/AiKeys*.test.ts* src/admin/aiKeys*.test.ts*`

## [Бесплатный аудит](code-map/audit.md)

Открытый аудит сайта на лендинге, отчет и PDF, заявки и срок их хранения, привязка отчета к кабинету.

- Сервер: `audit_*` `admin_leads_routes`
- Кабинет: `screens/Audit*` `auditKey*` `admin/Leads.*` `admin/leads.*`
- Документы: `CABINET.md` `AUDIT-PUBLIC.md` `AUDIT-AI.md`
- Тесты сервера: `cd app && pytest -q tests/test_audit_*.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Audit*.test.ts* src/auditKey*.test.ts* src/admin/Leads.test.ts*`

## [Отчеты и оповещения](code-map/reports.md)

Недельный и месячный отчет, результаты статей и Echo AI, сводки клиентам в Telegram, оповещения команде.

- Сервер: `notify/` `notify_routes` `alerts` `alert_channel` `api_errors` `client_mail` `weekly_*` `monthly_report*` `echo_results*` `site_report` `team_metrics` `search_updates`
- Кабинет: `screens/MonthlyReport*` `screens/monthlyReport*` `screens/Notify*` `screens/notify*` `screens/SiteReport*` `admin/NotifyBot*` `admin/notifyBot*` `admin/TeamAlert*`
- Документы: `CABINET.md` `WEEKLY-REPORT.md` `MONTHLY-REPORT.md` `TELEGRAM-NOTIFY.md`
- Тесты сервера: `cd app && pytest -q tests/test_alert_channel.py tests/test_notify_*.py tests/test_weekly_*.py tests/test_monthly_report.py tests/test_echo_results.py tests/test_site_report.py tests/test_team_metrics.py tests/test_team_alert_chat.py tests/test_client_mail.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/MonthlyReport*.test.ts* src/screens/Notify*.test.ts* src/screens/SiteReport*.test.ts* src/admin/NotifyBot*.test.ts* src/admin/TeamAlert*.test.ts*`

## [Финансы](code-map/finance.md)

Деньги компании: выписки, ДДС, оплаты клиентов, затраты и прибыльность.

- Сервер: `finance/` `finance_routes`
- Кабинет: `admin/Business*` `admin/LeadCredit*` `admin/Ledger*` `admin/ledger*` `admin/Organizations*` `admin/Payments*` `admin/payments*` `admin/Profitability*` `admin/profitability*`
- Документы: `ADMIN.md`
- Тесты сервера: `cd app && pytest -q tests/test_finance_*.py tests/test_payment_monthly_reference.py tests/test_site_costs.py tests/test_lead_credit.py`
- Тесты кабинета: `cd web && npx vitest run src/admin/Business*.test.ts* src/admin/LeadCredit*.test.ts* src/admin/Ledger*.test.ts* src/admin/ledger*.test.ts* src/admin/Organizations*.test.ts* src/admin/Payments*.test.ts* src/admin/payments*.test.ts* src/admin/Profitability*.test.ts*`
