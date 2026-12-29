# Статьи

Назначение: Статьи в кабинете, согласование, вклад и чтение статей, улучшения, исполнитель авторских статей.
Сервер: `articles_routes` `article_*` `page_address` `author_admission` `content_admission` `content_input` `queries_export` `phrases_export` `phrases_gate` `release_stop` `topic_value`
Кабинет: `screens/Article*` `screens/articles/`
Документы: `CABINET.md` `CONTENT-QUALITY.md` `CONTENT-GENERATION.md` `AUTHOR-CYCLE.md` `AUTHOR-RUN.md` `CONTENT-REPO.md` `ARTICLE-MEDIA.md`
Тесты: `test_articles_api` `test_article_*` `test_author_*` `test_content_*` `test_delivery_*`

Входы: `/api/articles*`, `POST /api/author/admission`. Исполнитель и проверки в `scripts/`: `author_*.py`, `check_articles.py`, `check_other_clients.py`, `revision_feedback.py`, `article_facts.py`. Правило ценности темы одно: `app/echo_api/topic_value.py`, скрипты берут его через `scripts/topic_value.py`.

Не ломать:
- Отчет о вкладе статей показывает только то, что действительно наше (решение 134).
- Правила допуска и проверки статей всегда полного уровня приемки.
