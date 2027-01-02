# Карта кода

Собрана скриптом `scripts/code_map.py` из файлов `docs/code-map/`: правь их, потом запусти скрипт.
Найди область задачи, открой ее файл (там входы и что нельзя ломать), начинай с названных путей.
Пути сервера от `app/echo_api/`, кабинета от `web/src/`, документов от `docs/`. Звездочка: любое окончание имени.
Общие для всех областей и названы только в «Ядре»: `web/src/api/`, `models.py`; миграции в `app/migrations/`.
Тесты сервера требуют базу: `app/README.md`, раздел «Проверки».

## [Ядро](code-map/core.md)

Запуск API, настройки, база и модели, шифрование, предел запросов, остановка фоновых процессов клиента.

- Сервер: `__init__` `__main__` `main` `routers` `route_tools` `api_routes` `config` `database` `db_probe` `models` `crypto` `rewrap` `body_limit` `source_limit` `gateway` `service_hold` `backup_check` `admin_engine_routes` `assets/`
- Кабинет: `App*` `main*` `api/` `ui/` `styles*` `admin/v10-business.css` `admin/EngineStatus*` `config*` `errors*` `appVersion*` `VersionWatch*` `change*` `brand*` `saveBlob*` `domain*` `domain/` `generated/` `qr/` `styles/` `test-setup*` `vite-env*`
- Документы: `CABINET.md` `ARCHITECTURE.md` `DATA-INTEGRITY.md` `BACKUP.md` `DESIGN-SYSTEM.md`
- Тесты сервера: `cd app && pytest -q tests/test_body_*.py tests/test_database_cleanup.py tests/test_db_turn.py tests/test_enc_coverage.py tests/test_health.py tests/test_rate_limit.py tests/test_schema_isolation.py tests/test_migrations_expanding.py tests/test_routers.py tests/test_route_tools.py tests/test_backup_check.py tests/test_admin_engine.py tests/test_stable_text.py tests/test_service_hold*.py`
- Тесты кабинета: `cd web && npx vitest run src/App src/main src/api/ src/ui/ src/styles src/admin/EngineStatus src/config src/errors src/appVersion src/VersionWatch src/change src/brand src/saveBlob src/domain src/domain/ src/generated/ src/qr/ src/styles/ src/test-setup src/vite-env`

## [Вход и доступ](code-map/access.md)

Вход (Яндекс ID, почта, пароль, TOTP), сеансы, роли, приглашения по ссылке, режим поддержки, команда админов.

- Сервер: `access` `access_github*` `access_invites` `access_page` `access_providers` `access_routes` `access_site` `access_social*` `access_telegram` `account_*` `auth_*` `email_*` `mail` `mail_check` `mail_templates` `mail_unsubscribe` `mfa*` `totp*` `passwords` `support*` `team_routes` `work_access` `admin_routes` `admin_invite_mail` `admin_audit_routes`
- Кабинет: `auth/` `screens/Login*` `screens/AccessInvite*` `screens/Account*` `screens/Sessions*` `screens/Email*` `screens/Support*` `accessLink*` `accessGithub*` `connectGuide*` `roles*` `admin/Team.*` `admin/TeamRights*` `admin/Audit*` `admin/Totp*` `admin/totp*` `admin/team*` `admin/Admin*` `admin/reauthText*`
- Документы: `CABINET.md` `ADMIN.md` `ACCOUNT-SWITCH.md` `EMAIL.md` `oauth-yandex.md`
- Тесты сервера: `cd app && pytest -q tests/test_access_*.py tests/test_connect_guide.py tests/test_account_*.py tests/test_login.py tests/test_logout_all.py tests/test_email_login.py tests/test_mail.py tests/test_mail_unsubscribe.py tests/test_password_*.py tests/test_admin_totp*.py tests/test_admin_team.py tests/test_admin_audit.py tests/test_support_*.py tests/test_owner_from_code.py tests/test_work_*.py`
- Тесты кабинета: `cd web && npx vitest run src/auth/ src/screens/Login src/screens/AccessInvite src/screens/Account src/screens/Sessions src/screens/Email src/screens/Support src/accessLink src/accessGithub src/connectGuide src/roles src/admin/Team. src/admin/TeamRights src/admin/Audit src/admin/Totp src/admin/totp src/admin/team src/admin/Admin src/admin/reauthText`

## [Клиенты и услуга](code-map/clients.md)

Проекты человека, карточка клиента в админке, приглашения, тариф и пакет, ход работы, отключение сайта, удаление данных.

- Сервер: `projects*` `project_handoff_routes` `client_asks*` `client_contacts` `client_delete` `client_invite*` `client_overview` `client_progress` `client_rows` `client_slug` `client_stage` `client_stall` `stall_words` `clients_routes` `deletion_*` `domain_move*` `facts_need` `hidden_projects` `package_routes` `service_activation*` `service_package` `sales*` `proposal*` `site_off*` `sites_overview` `team_project`
- Кабинет: `screens/Project*` `screens/Package*` `screens/packageText*` `screens/Deletion*` `screens/deletion*` `screens/MySites*` `screens/Team*` `screens/Settings*` `screens/SettingRows*` `screens/Layout*` `screens/Sections*` `screens/AdminNav*` `screens/SiteOff*` `screens/Help*` `help*` `admin/Client*` `admin/client*` `admin/clients/` `admin/Deletion*` `admin/deletion*` `admin/DomainMove*` `admin/Service*` `admin/SlugCell*` `admin/ManageSettings*`
- Документы: `CABINET.md` `HELP.md` `PROJECTS.md` `SERVICE-CABINET.md` `SITE-SERVICE.md` `TEAM.md` `DATA-DELETION.md` `CLIENT-PIPELINE.md` `INTERNAL-CLIENTS.md`
- Тесты сервера: `cd app && pytest -q tests/test_projects*.py tests/test_project_handoff.py tests/test_client_*.py tests/test_admin_client*.py tests/test_admin_pause.py tests/test_deletion_*.py tests/test_domain_move.py tests/test_facts_need.py tests/test_hidden_projects.py tests/test_service_activation.py tests/test_service_default.py tests/test_service_earlier.py tests/test_service_journey.py tests/test_service_package.py tests/test_sales_workspace.py tests/test_proposals.py tests/test_site_off.py tests/test_sites_overview.py tests/test_team_project.py tests/test_merge_rules.py tests/test_turnkey_journey.py tests/test_cabinet_integration.py tests/test_rev427_break.py tests/test_month_override.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Project src/screens/Package src/screens/packageText src/screens/Deletion src/screens/deletion src/screens/MySites src/screens/Team src/screens/Settings src/screens/SettingRows src/screens/Layout src/screens/Sections src/screens/AdminNav src/screens/SiteOff src/screens/Help src/help src/admin/Client src/admin/client src/admin/clients/ src/admin/Deletion src/admin/deletion src/admin/DomainMove src/admin/Service src/admin/SlugCell src/admin/ManageSettings`

## [Подключения](code-map/connections.md)

Доступы клиента к Яндексу, Google, WordPress, репозиторию сайта, Telegram, ВКонтакте и Тильде.

- Сервер: `connections` `yandex_oauth` `yandex_api` `google_oauth` `google_api` `google_routes` `github_app*` `github_oidc` `gh_guard` `repo_*` `admin_repo_routes` `admin_tilda_routes` `tg_*` `vk_*` `threads_*` `dzen_*` `webmaster` `webmaster_routes` `resource_match` `token_health` `wp_*` `shown_version` `attempts`
- Кабинет: `screens/Connect*` `screens/connections-screen*` `screens/Github*` `screens/GoogleAccess*` `screens/GoogleSetup*` `screens/ProviderGuide*` `screens/ReconnectBanner*` `screens/RepoAccess*` `screens/ResourceParts*` `screens/TelegramAccess*` `screens/VkAccess*` `screens/ThreadsAccess*` `threadsChannel*` `screens/Dzen*` `screens/dzen*` `screens/WebmasterVerify*` `screens/WordPressAccess*` `screens/WordPressSection*` `screens/SetupSteps*` `screens/DnsRecordCard*` `screens/CopyForAi*` `screens/Guide*` `screens/Handoff*` `connectReturn*` `connections*` `expectedSite*` `discoverCache*` `dnsGuide*` `google*` `providers*` `resources*` `repoAccess*` `tgChannel*` `vkChannel*` `wizard*` `setup.*` `guides*` `guides/` `admin/RepoFormat*` `admin/repoFormat*`
- Документы: `CABINET.md` `oauth-google.md` `oauth-yandex.md` `GITHUB-APP.md` `SITE-REPO.md` `TELEGRAM.md` `VK.md` `THREADS.md` `SEO-INTEGRATIONS.md` `CONNECT-AUTO.md` `CONNECT-HANDOFF.md`
- Тесты сервера: `cd app && pytest -q tests/test_attempts.py tests/test_connections.py tests/test_google.py tests/test_google_scopes.py tests/test_google_whitelist.py tests/test_github_app.py tests/test_gh_guard.py tests/test_repo_*.py tests/test_tg_channel.py tests/test_vk_access.py tests/test_threads_access.py tests/test_dzen*.py tests/test_webmaster.py tests/test_webmaster_rights.py tests/test_resource_match.py tests/test_token_health.py tests/test_wp_*.py tests/test_yandex_oauth.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Connect src/screens/connections-screen src/screens/Github src/screens/GoogleAccess src/screens/GoogleSetup src/screens/ProviderGuide src/screens/ReconnectBanner src/screens/RepoAccess src/screens/ResourceParts src/screens/TelegramAccess src/screens/VkAccess src/screens/ThreadsAccess src/threadsChannel src/screens/Dzen src/screens/dzen src/screens/WebmasterVerify src/screens/WordPressAccess src/screens/WordPressSection src/screens/SetupSteps src/screens/DnsRecordCard src/screens/CopyForAi src/screens/Guide src/screens/Handoff src/connectReturn src/connections src/expectedSite src/discoverCache src/dnsGuide src/google src/providers src/resources src/repoAccess src/tgChannel src/vkChannel src/wizard src/setup. src/guides src/guides/ src/admin/RepoFormat src/admin/repoFormat`

## [Числа и сборщики](code-map/numbers.md)

Сбор Метрики, Вебмастера, Google и PageSpeed, история по дням, экраны «Аналитика» и «Здоровье сайта».

- Сервер: `metrika_*` `metric_*` `webmaster_collect` `webmaster_probe` `webmaster_queries` `search_split` `brand_queries` `query_mask` `webmaster_sitemap` `google_metrics` `pagespeed_collect` `first_collect` `fresh_numbers` `collect_budget` `collect_run` `account_limit` `numbers_summary` `analytics_*` `lead_goals*` `traffic_sources*` `insights` `site_health*` `site_pages*` `site_page_days` `site_baseline` `admin_baseline_routes` `wm_*` `admin_wm_details_routes`
- Кабинет: `screens/Analytics*` `screens/analytics*` `screens/analytics/` `screens/Home*` `screens/home*` `screens/home/` `screens/SiteHealth*` `screens/siteHealth*` `screens/SitePages*` `screens/sitePages*` `screens/siteSearch*` `screens/siteNext*` `screens/WhatChanged*` `screens/SearchSplit*` `screens/searchSplit*` `screens/FreshNow*` `screens/LeadGoals*` `screens/WeeklyReport*` `screens/weeklyReport*` `screens/results*` `screens/emptyScreens*` `fresh*` `home*` `overview*` `admin/Baseline*` `admin/Webmaster*`
- Документы: `CABINET.md` `ANALYTICS-FILTERS.md` `HOME-RESULTS.md` `WHAT-CHANGED.md` `SEARCH-SPLIT.md`
- Тесты сервера: `cd app && pytest -q tests/test_metrika_*.py tests/test_metric_*.py tests/test_webmaster_collect.py tests/test_webmaster_queries.py tests/test_search_split.py tests/test_brand_queries.py tests/test_query_mask.py tests/test_webmaster_sitemap_api.py tests/test_google_metrics.py tests/test_pagespeed_collect.py tests/test_first_collect.py tests/test_fresh_numbers.py tests/test_yandex_numbers_daily.py tests/test_collect_budget.py tests/test_collect_run.py tests/test_account_limit.py tests/test_numbers_summary.py tests/test_analytics_scope.py tests/test_lead_*.py tests/test_traffic_sources.py tests/test_insights.py tests/test_site_health.py tests/test_gsc_closed.py tests/test_site_pages.py tests/test_site_page_days.py tests/test_site_baseline.py tests/test_auto_baseline.py tests/test_wm_*.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Analytics src/screens/analytics src/screens/analytics/ src/screens/Home src/screens/home src/screens/home/ src/screens/SiteHealth src/screens/siteHealth src/screens/SitePages src/screens/sitePages src/screens/siteSearch src/screens/siteNext src/screens/WhatChanged src/screens/SearchSplit src/screens/searchSplit src/screens/FreshNow src/screens/LeadGoals src/screens/WeeklyReport src/screens/weeklyReport src/screens/results src/screens/emptyScreens src/fresh src/home src/overview src/admin/Baseline src/admin/Webmaster`

## [Сайт клиента](code-map/site.md)

Проба и диагностика сайта, план оптимизации, безопасная правка, настройка под ключ, блог на поддомене, IndexNow.

- Сервер: `blog*` `domain_info` `domain_names` `improve_text` `improve_wp` `indexnow*` `own_sites` `page_edit*` `page_improve*` `page_lift` `page_merge*` `page_check` `page_trials` `page_watch*` `learning_cycle` `robots_txt` `site_blog` `site_check` `site_connections` `site_diagnostics` `site_edit*` `site_index*` `site_links` `admin_site_links_routes` `admin_page_edit_routes` `admin_site_edit_routes` `admin_page_merge_routes` `site_plan*` `site_probe` `site_retire` `site_setup*` `ai_bots*`
- Кабинет: `screens/Blog*` `screens/PageCycle*` `screens/PageEdit*` `pageEdit*` `screens/PageTrial*` `screens/PageWatch*` `screens/QuickSite*` `screens/SiteConnections*` `screens/SiteEdit*` `screens/siteEdit*` `screens/SitePlan*` `screens/sitePlan*` `screens/SiteSetupCard*` `screens/Found*` `screens/FirstDiagnostics*` `blogConnect*` `blogPlace*` `siteSetup*` `setupTasks*` `found*`
- Документы: `CABINET.md` `PAGE-POLICY.md` `SITE-SETUP.md` `CLIENT-BLOG.md` `CONNECT-BLOG.md` `INDEXNOW.md` `AI-BOTS.md` `PAGE-EDIT.md` `PAGE-IMPROVE.md` `PAGE-LIFT.md` `PAGE-TRIALS.md` `LEARNING-CYCLE.md`
- Тесты сервера: `cd app && pytest -q tests/test_blog*.py tests/test_domain_info.py tests/test_improve_channel.py tests/test_indexnow*.py tests/test_own_sites.py tests/test_page_edit.py tests/test_page_improve*.py tests/test_page_lift.py tests/test_admin_page_edit.py tests/test_page_file.py tests/test_page_merge.py tests/test_page_merge_files.py tests/test_page_links.py tests/test_page_trials.py tests/test_learning_cycle.py tests/test_page_watch.py tests/test_page_check.py tests/test_site_blog.py tests/test_site_check.py tests/test_site_diagnostics.py tests/test_site_domain_lock.py tests/test_site_edit*.py tests/test_site_index.py tests/test_site_links.py tests/test_admin_site_links.py tests/test_site_plan*.py tests/test_site_probe.py tests/test_site_retire.py tests/test_site_setup*.py tests/test_ai_bots.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Blog src/screens/PageCycle src/screens/PageEdit src/pageEdit src/screens/PageTrial src/screens/PageWatch src/screens/QuickSite src/screens/SiteConnections src/screens/SiteEdit src/screens/siteEdit src/screens/SitePlan src/screens/sitePlan src/screens/SiteSetupCard src/screens/Found src/screens/FirstDiagnostics src/blogConnect src/blogPlace src/siteSetup src/setupTasks src/found`

## [Компания и бриф](code-map/company.md)

Бриф клиента, «О компании» с автозаполнением с сайта, анализ бизнеса и сайта, проверка персональных данных.

- Сервер: `brief` `company_*` `client_analysis*` `page_capture` `pii` `labels`
- Кабинет: `screens/Brief*` `screens/brief*` `screens/Company*` `screens/companyProfile/` `screens/AnalysisSteps*` `analysis.*` `brief*` `companyForm*` `connectPrompts*` `admin/Brief*`
- Документы: `CABINET.md` `COMPANY-PROFILE.md` `ONBOARDING.md`
- Тесты сервера: `cd app && pytest -q tests/test_brief*.py tests/test_company_*.py tests/test_eval_company_profile.py tests/test_client_analysis.py tests/test_labels.py tests/test_abroad.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Brief src/screens/brief src/screens/Company src/screens/companyProfile/ src/screens/AnalysisSteps src/analysis. src/brief src/companyForm src/connectPrompts src/admin/Brief`

## [Стратегия](code-map/strategy.md)

Набор тем, план месяца и его согласование, калитка выпуска по индексации, вход генерации статей.

- Сервер: `strategy*` `admin_strategy_routes` `topics_input` `generation_input` `query_norm` `topic_research` `niche_reach` `topic_groups` `index_gate` `admin_index_gate_routes`
- Кабинет: `screens/Strategy*` `screens/strategy*` `screens/PlanMonth*` `screens/planMonth*` `admin/Strategy*`
- Документы: `CABINET.md` `STRATEGY.md` `INDEX-GATE.md` `CONTENT-GENERATION.md` `TOPIC-RESEARCH.md` `NICHE-REACH.md`
- Тесты сервера: `cd app && pytest -q tests/test_strategy*.py tests/test_index_gate.py tests/test_topic_research.py tests/test_niche_reach.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Strategy src/screens/strategy src/screens/PlanMonth src/screens/planMonth src/admin/Strategy`

## [Статьи](code-map/articles.md)

Статьи в кабинете, согласование, вклад и чтение статей, улучшения, исполнитель авторских статей.

- Сервер: `articles_routes` `article_*` `page_address` `author_admission` `content_admission` `content_input` `queries_export` `phrases_export` `phrases_gate` `release_stop` `topic_value`
- Кабинет: `screens/Article*` `screens/articles/`
- Документы: `CABINET.md` `CONTENT-QUALITY.md` `CONTENT-GENERATION.md` `AUTHOR-CYCLE.md` `AUTHOR-RUN.md` `CONTENT-REPO.md` `ARTICLE-MEDIA.md`
- Тесты сервера: `cd app && pytest -q tests/test_articles_api.py tests/test_article_*.py tests/test_author_*.py tests/test_content_*.py tests/test_delivery_*.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Article src/screens/articles/`

## [Публикация](code-map/publishing.md)

Выпуск согласованных статей на площадки без дублей и пачек, ручная публикация, анонсы, защита после восстановления базы.

- Сервер: `publishing/` `publishers/` `publishing_routes` `publish_*` `publisher_guard_routes` `admin_publication_routes` `manual_routes` `telegram_publisher` `post_results*`
- Кабинет: `screens/Publishing*` `screens/ManualPublishing*` `screens/Published*` `admin/ManualMarks*` `admin/Attention*` `admin/attention*` `admin/SendingHold*` `admin/holdModel*`
- Документы: `CABINET.md` `PUBLISHING.md` `TILDA-PUBLISHER.md` `SITE-REPO.md` `TELEGRAM.md` `SOCIAL-POSTS.md` `WP-STAND.md`
- Тесты сервера: `cd app && pytest -q tests/test_publisher*.py tests/test_publishing_*.py tests/test_publication_attention.py tests/test_publish_connection.py tests/test_manual_publication.py tests/test_article_prices.py tests/test_announce.py tests/test_crosspost.py tests/test_live_page_*.py tests/test_tilda_*.py tests/test_telegram_publisher.py tests/test_import_removed_*.py tests/test_topic_sets_delivery.py tests/test_site_repo_*.py tests/test_service_publication.py tests/test_vk_channel.py tests/test_threads_channel.py tests/test_post_results.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Publishing src/screens/ManualPublishing src/screens/Published src/admin/ManualMarks src/admin/Attention src/admin/attention src/admin/SendingHold src/admin/holdModel`

## [Нейросети](code-map/ai.md)

Панель контрольных вопросов, замеры ответов нейросетей, расходы и лимиты, выводы для команды.

- Сервер: `ai_answer` `ai_insights` `ai_keys` `ai_launch` `ai_panel*` `ai_probe_*` `ai_providers` `ai_results` `admin_ai_*`
- Кабинет: `screens/AiVisibility*` `screens/aiVisibility*` `admin/AiKeys*` `admin/aiKeys*` `admin/AiProbe*` `admin/aiProbe*` `admin/AiPanelEditor*` `api/aiProbe*`
- Документы: `CABINET.md` `AI-VISIBILITY.md` `AI-PROBE-PROVIDERS.md` `AI-PROBE-STORAGE.md` `AI-INSIGHTS.md`
- Тесты сервера: `cd app && pytest -q tests/test_ai_answer.py tests/test_ai_insights.py tests/test_ai_launch.py tests/test_ai_panel*.py tests/test_ai_probe_*.py tests/test_ai_results.py tests/test_admin_ai_*.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/AiVisibility src/screens/aiVisibility src/admin/AiKeys src/admin/aiKeys src/admin/AiProbe src/admin/aiProbe src/admin/AiPanelEditor src/api/aiProbe`

## [Бесплатный аудит](code-map/audit.md)

Открытый аудит сайта на лендинге, отчет и PDF, аудит для продаж в админке, заявки и срок их хранения, привязка отчета к кабинету.

- Сервер: `audit_*` `lead_mail` `admin_leads_routes` `sales` `sales_routes` `sales_audit` `vk_reader` `admin_sales_audit_routes`
- Кабинет: `screens/Audit*` `auditKey*` `admin/Leads*` `admin/LeadCo*` `admin/leads*` `admin/Sale*` `admin/sales*` `admin/AddLead*` `admin/Proposal*` `admin/SiteBot*` `admin/VkKey*`
- Документы: `CABINET.md` `AUDIT-PUBLIC.md` `AUDIT-AI.md`
- Тесты сервера: `cd app && pytest -q tests/test_audit_*.py tests/test_lead_mail.py tests/test_sales_*.py tests/test_site_bot.py tests/test_vk_reader.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/Audit src/auditKey src/admin/Leads src/admin/LeadCo src/admin/leads src/admin/Sale src/admin/sales src/admin/AddLead src/admin/Proposal src/admin/SiteBot src/admin/VkKey`

## [Отчеты и оповещения](code-map/reports.md)

Недельный и месячный отчет, результаты статей и Echo AI, сводки клиентам в Telegram, оповещения команде.

- Сервер: `notify/` `notify_routes` `alerts` `alert_channel` `job_health` `tg_target` `api_errors` `client_mail` `weekly_*` `monthly_report*` `echo_results*` `site_report` `team_metrics` `search_updates`
- Кабинет: `screens/MonthlyReport*` `screens/monthlyReport*` `screens/Notify*` `screens/MailQuestion*` `screens/notify*` `screens/SiteReport*` `admin/NotifyBot*` `admin/notifyBot*` `admin/TeamAlert*` `admin/TopicForm*`
- Документы: `CABINET.md` `WEEKLY-REPORT.md` `MONTHLY-REPORT.md` `TELEGRAM-NOTIFY.md`
- Тесты сервера: `cd app && pytest -q tests/test_alert_channel.py tests/test_job_health.py tests/test_notify_*.py tests/test_weekly_*.py tests/test_monthly_report.py tests/test_echo_results.py tests/test_site_report.py tests/test_team_metrics.py tests/test_team_alert_chat.py tests/test_client_mail.py`
- Тесты кабинета: `cd web && npx vitest run src/screens/MonthlyReport src/screens/monthlyReport src/screens/Notify src/screens/MailQuestion src/screens/notify src/screens/SiteReport src/admin/NotifyBot src/admin/notifyBot src/admin/TeamAlert src/admin/TopicForm`

## [Финансы](code-map/finance.md)

Деньги компании: выписки, ДДС, оплаты клиентов, затраты и прибыльность.

- Сервер: `finance/` `finance_routes`
- Кабинет: `admin/AccountNotChosen*` `admin/ClientPayment*` `admin/Business*` `admin/LeadCredit*` `admin/FinanceView*` `admin/FinanceMore*` `admin/LinkCard*` `admin/Ledger*` `admin/ledger*` `admin/Organizations*` `admin/Payments*` `admin/payments*` `admin/Profitability*` `admin/profitability*` `admin/Receipts*`
- Документы: `ADMIN.md`
- Тесты сервера: `cd app && pytest -q tests/test_finance_*.py tests/test_payment_monthly_reference.py tests/test_site_costs.py tests/test_lead_credit.py`
- Тесты кабинета: `cd web && npx vitest run src/admin/AccountNotChosen src/admin/ClientPayment src/admin/Business src/admin/LeadCredit src/admin/FinanceView src/admin/FinanceMore src/admin/LinkCard src/admin/Ledger src/admin/ledger src/admin/Organizations src/admin/Payments src/admin/payments src/admin/Profitability src/admin/profitability src/admin/Receipts`
