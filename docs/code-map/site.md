# Сайт клиента

Назначение: Проба и диагностика сайта, план оптимизации, безопасная правка, настройка под ключ, блог на поддомене, IndexNow.
Сервер: `blog*` `domain_info` `domain_names` `indexnow*` `own_sites` `page_edit*` `page_improve*` `page_merge*` `page_trials` `page_watch*` `learning_cycle` `site_blog` `site_check` `site_connections` `site_diagnostics` `site_edit*` `site_index*` `site_links` `admin_site_links_routes` `admin_page_edit_routes` `admin_site_edit_routes` `admin_page_merge_routes` `site_plan*` `site_probe` `site_setup*` `ai_bots*`
Кабинет: `screens/Blog*` `screens/PageCycle*` `screens/PageEdit*` `pageEdit*` `screens/PageTrial*` `screens/PageWatch*` `screens/QuickSite*` `screens/SiteConnections*` `screens/SiteEdit*` `screens/siteEdit*` `screens/SitePlan*` `screens/sitePlan*` `screens/SiteSetupCard*` `screens/Found*` `screens/FirstDiagnostics*` `blogConnect*` `blogPlace*` `siteSetup*` `setupTasks*` `found*`
Документы: `CABINET.md` `SITE-SETUP.md` `CLIENT-BLOG.md` `CONNECT-BLOG.md` `INDEXNOW.md` `AI-BOTS.md` `PAGE-EDIT.md` `PAGE-IMPROVE.md` `PAGE-TRIALS.md` `LEARNING-CYCLE.md`
Тесты: `test_blog*` `test_domain_info` `test_indexnow*` `test_own_sites` `test_page_edit` `test_page_improve` `test_admin_page_edit` `test_page_file` `test_page_merge` `test_page_merge_files` `test_page_links` `test_page_trials` `test_learning_cycle` `test_page_watch` `test_site_blog` `test_site_check` `test_site_diagnostics` `test_site_domain_lock` `test_site_edit*` `test_site_index` `test_site_links` `test_admin_site_links` `test_site_plan*` `test_site_probe` `test_site_setup*` `test_ai_bots`

Входы: `/api/site/plan`, `/api/site/edit`, `/api/site/page-edit`, `/api/site/page-merge`, `/api/admin/clients/{id}/page-edit`, `/page-merge` и `/site-edit` (экран `web/src/admin/ClientPages.tsx`), `/api/site/setup`, `/api/blog`, служба `python -m echo_api.ai_bots_service`.

Не ломать:
- Сайт клиента читается только по публичным адресам (защита от SSRF в `site_probe`), план ничего на сайте не меняет.
- Правка сайта клиента (`site_edit`, решение 109): по умолчанию выключена, только записи нашего публикатора, с предпросмотром и согласием владельца; старые записи отдельным разрешением `old_*`, согласует сотрудник (решение 1598), только через плагин с `keeps_text`; исход «unknown» не повторяется вслепую.
- Правка вышедших страниц (`page_edit`, docs/PAGE-EDIT.md): отдельное разрешение владельца и согласие человека на каждую правку, кроме заголовка и описания слабых страниц по нынешнему тексту разрешения (`page_improve`, docs/PAGE-IMPROVE.md); меняются только значения `title` и `description` или вставляется одна ссылка в простой абзац (`publishing/page_links`), остальные байты файла те же; файл изменился, ничего не сливаем.
