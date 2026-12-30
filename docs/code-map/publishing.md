# Публикация

Назначение: Выпуск согласованных статей на площадки без дублей и пачек, ручная публикация, анонсы, защита после восстановления базы.
Сервер: `publishing/` `publishers/` `publishing_routes` `publish_*` `publisher_guard_routes` `admin_publication_routes` `manual_routes` `telegram_publisher` `post_results*`
Кабинет: `screens/Publishing*` `screens/ManualPublishing*` `screens/Published*` `admin/ManualMarks*` `admin/Attention*` `admin/attention*` `admin/SendingHold*` `admin/holdModel*`
Документы: `CABINET.md` `PUBLISHING.md` `TILDA-PUBLISHER.md` `SITE-REPO.md` `TELEGRAM.md` `SOCIAL-POSTS.md` `WP-STAND.md`
Тесты: `test_publisher*` `test_publishing_*` `test_publication_attention` `test_publish_connection` `test_manual_publication` `test_article_prices` `test_announce` `test_crosspost` `test_live_page_*` `test_tilda_*` `test_telegram_publisher` `test_import_removed_*` `test_topic_sets_delivery` `test_site_repo_*` `test_service_publication` `test_vk_channel` `test_threads_channel` `test_post_results`

Входы: `python -m echo_api.publishing status|run|import` (таймер `echo-publisher`). Описание приема: `ARCHITECTURE.md`, «Публикация без дублей».

Не ломать:
- Неизвестный исход не повторяется вслепую: сначала сверка с площадкой.
- Адаптер площадки не знает о базе и таблице `publication`.
- После восстановления базы отправка запрещена до сверки (`restore_guard`, решение 86).
