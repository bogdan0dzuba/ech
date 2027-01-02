# Числа и сборщики

Назначение: Сбор Метрики, Вебмастера, Google и PageSpeed, история по дням, экраны «Аналитика» и «Здоровье сайта».
Сервер: `metrika_*` `metric_*` `webmaster_collect` `webmaster_probe` `webmaster_queries` `search_split` `brand_queries` `query_mask` `webmaster_sitemap` `google_metrics` `pagespeed_collect` `first_collect` `fresh_numbers` `collect_budget` `collect_run` `account_limit` `numbers_summary` `analytics_*` `lead_goals*` `traffic_sources*` `insights` `site_health*` `site_pages*` `site_page_days` `site_baseline` `admin_baseline_routes` `wm_*` `admin_wm_details_routes`
Кабинет: `screens/Analytics*` `screens/analytics*` `screens/analytics/` `screens/Home*` `screens/home*` `screens/home/` `screens/SiteHealth*` `screens/siteHealth*` `screens/SitePages*` `screens/sitePages*` `screens/siteSearch*` `screens/siteNext*` `screens/WhatChanged*` `screens/SearchSplit*` `screens/searchSplit*` `screens/FreshNow*` `screens/LeadGoals*` `screens/WeeklyReport*` `screens/weeklyReport*` `screens/results*` `screens/emptyScreens*` `fresh*` `home*` `overview*` `admin/Baseline*` `admin/Webmaster*`
Документы: `CABINET.md` `ANALYTICS-FILTERS.md` `HOME-RESULTS.md` `WHAT-CHANGED.md` `SEARCH-SPLIT.md`
Тесты: `test_metrika_*` `test_metric_*` `test_webmaster_collect` `test_webmaster_queries` `test_search_split` `test_brand_queries` `test_query_mask` `test_webmaster_sitemap_api` `test_google_metrics` `test_pagespeed_collect` `test_first_collect` `test_fresh_numbers` `test_yandex_numbers_daily` `test_collect_budget` `test_collect_run` `test_account_limit` `test_numbers_summary` `test_analytics_scope` `test_lead_*` `test_traffic_sources` `test_insights` `test_site_health` `test_gsc_closed` `test_site_pages` `test_site_page_days` `test_site_baseline` `test_auto_baseline` `test_wm_*`

Входы: суточные сборщики запускает `token_health` (область «Подключения», таймер `echo-token-health`), цикл по клиентам, замок запуска и ключ доступа общие (`collect_run.py`; у PageSpeed цикл свой), `/api/site/*`. Блок результатов Главной `/api/home/results` в области «Отчеты».

Не ломать:
- Нет данных не равно нулю: пропуск и сбой сборщика не пишут ноль.
- Числа Google не отдаются режиму поддержки и в журнал (решение 110).
