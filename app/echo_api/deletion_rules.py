"""Правила удаления данных клиента по каждой таблице (Issue #627, docs/DATA-DELETION.md, разделы 3 и 5.3, решение 139).

По образцу MERGE_RULES (auth_service.py, решение 50): у КАЖДОЙ таблицы метаданных есть правило, тест
test_deletion_rules_cover_every_table падает на новой таблице без правила, поэтому таблица с данными клиента не может
молча остаться после исполнения. Правила:

- delete: строки клиента удаляются (`client_id = id клиента`), в порядке DELETE_ORDER;
- person: данные человека; удаляются вместе с человеком, если он не состоит в других клиентах (раздел 3, группа А);
- anonymize: строка остается без сведений о клиенте и человеке (заглушка клиента, журналы-подтверждения);
- keep_finance: обязательное хранение денег (группа И), строки не трогаются, доступ ограничивает PR 6 плана;
- keep_proof: подтверждение исполнения (заявка на удаление): остается, свободный текст стирается;
- not_client_data: служебная таблица без данных клиента (группа К); ссылки на человека в ней обнуляет SET NULL.

Порядок удаления задается явно, а не каскадом: каскад удалил бы журнал действий и входы поддержки раньше выгрузки
в акт (раздел 5.4), а число строк не совпало бы с сухим прогоном. Тест проверяет, что каждая таблица идет раньше
таблиц, на которые она ссылается, поэтому ни одна строка не уходит каскадом незамеченной.
"""
from dataclasses import dataclass

from echo_api.finance.finance_db import DELETION_RULES_FINANCE, REMAINS_FINANCE

DELETE = "delete"
PERSON = "person"
ANONYMIZE = "anonymize"
KEEP_FINANCE = "keep_finance"
KEEP_PROOF = "keep_proof"
NOT_CLIENT_DATA = "not_client_data"
ACTIONS = (DELETE, PERSON, ANONYMIZE, KEEP_FINANCE, KEEP_PROOF, NOT_CLIENT_DATA)


@dataclass(frozen=True)
class Rule:
    action: str
    group: str  # группа раздела 3 docs/DATA-DELETION.md: А-К
    what: str  # категория данных для акта, без значений


DELETION_RULES: dict[str, Rule] = {
    # А. Человек (аккаунт): удаляется, только если не состоит в других клиентах и не админ (client_delete.persons)
    "app_user": Rule(PERSON, "А", "аккаунт: почта, логин и id Яндекса, имя, даты входа"),
    "consent": Rule(PERSON, "А", "согласия на обработку и оферту"),
    "user_session": Rule(PERSON, "А", "сеансы входа"),
    "user_totp": Rule(PERSON, "А", "второй фактор входа"),
    "email_challenge": Rule(PERSON, "А", "коды входа по почте"),
    "user_password": Rule(PERSON, "А", "постоянный пароль входа: зашифрованный хеш (решение 900)"),
    "access_grant": Rule(PERSON, "А", "допуск к регистрации и приглашения по почте или логину: адрес, компания, сайт, "
                                     "контакт, комментарий, условия тарифа"),
    "membership": Rule(DELETE, "А", "членство людей в клиенте"),
    "platform_audit_log": Rule(ANONYMIZE, "А", "журнал платформы: подробности записей о клиенте"),
    # Б. Клиент, сайты, стратегия
    "client": Rule(ANONYMIZE, "Б", "название, slug, пауза, лимиты, контакт для связи клиента, адрес канала в Дзене"),
    "site": Rule(DELETE, "Б", "сайты клиента"),
    "client_blog": Rule(DELETE, "Б", "блог на поддомене"),
    "site_probe": Rule(DELETE, "Б", "проверки сайта"),
    "site_plan": Rule(DELETE, "Б", "план оптимизации сайта"),
    "site_baseline": Rule(DELETE, "Б", "исходный срез сайта"),
    "site_baseline_item": Rule(DELETE, "Б", "показатели исходного среза"),
    "site_index": Rule(DELETE, "Б", "индекс страниц по карте сайта"),
    "site_index_page": Rule(DELETE, "Б", "страницы индекса"),
    "wm_sync": Rule(DELETE, "Б", "отправка карты сайта в Вебмастер"),
    "wm_query": Rule(DELETE, "Д", "запросы Яндекс Вебмастера клиента (#679)"),
    "search_split": Rule(DELETE, "Д", "переходы из поиска по названию компании и без него (#2055)"),
    "wm_snapshot": Rule(DELETE, "Д", "подробности Яндекс Вебмастера: проблемы сайта, события страниц, ссылки (#973)"),
    "yandex_qa_day": Rule(DELETE, "Д", "дни мониторинга запросов Яндекса клиента (#608)"),
    "yandex_qa_run": Rule(DELETE, "Д", "пересмотр дней Яндексом по чтениям, без показов и кликов (#2069)"),
    "article_search_day": Rule(DELETE, "Д", "показы и клики Яндекса по адресу статьи по дням (#608)"),
    "site_traffic_day": Rule(DELETE, "Д", "визиты и заявки по источнику визита по дням (#613)"),
    "site_traffic_state": Rule(DELETE, "Д", "состояние сбора визитов по источнику (#613)"),
    "site_page_window": Rule(DELETE, "Д", "страницы сайта по данным Метрики за период: визиты, заявки (решение 872)"),
    "site_page_day": Rule(DELETE, "Д", "страницы сайта по данным Метрики по дням: визиты, заявки (Issue #760)"),
    "weekly_report_part": Rule(DELETE, "Д", "части недельного отчета клиенту: числа недели, сводки по системам (#719)"),
    "monthly_report_part": Rule(DELETE, "Д", "части месячного отчета клиенту: числа месяца, материалы (#1315)"),
    "weekly_signal": Rule(DELETE, "Д", "сигналы недельного отчета: находки правил, без текста запросов (#720)"),
    "indexnow_submission": Rule(DELETE, "Б", "уведомления IndexNow"),
    "strategy": Rule(DELETE, "Б", "стратегия и план тем"),
    "strategy_topic_set": Rule(DELETE, "Б", "наборы тем"),
    "strategy_topic_veto": Rule(DELETE, "Б", "отказы от тем"),
    "strategy_topic_review": Rule(DELETE, "Б", "решения по темам"),
    "strategy_topic_ymyl": Rule(DELETE, "Б", "тематика ymyl тем, названная человеком"),
    "strategy_topic_note": Rule(DELETE, "Б", "комментарии клиента к темам плана месяца"),
    "strategy_topic_pin": Rule(DELETE, "Б", "замены тем плана месяца из резерва"),
    "site_edit": Rule(DELETE, "Б", "правки сайта со снимками текста"),
    "site_edit_event": Rule(DELETE, "Б", "события правок сайта"),
    "site_edit_setting": Rule(DELETE, "Б", "настройки правок сайта"),
    "site_setup": Rule(DELETE, "Б", "настройка сайта: согласие владельца и состояние наблюдения (Issue 1207)"),
    "site_setup_op": Rule(DELETE, "Б", "журнал настройки сайта: номер счетчика, код подтверждения, номер запроса"),
    "google_site": Rule(DELETE, "Б", "добавление сайта в Search Console: ход и код подтверждения (Issue 357)"),
    # В. «О компании» с автозаполнением (решение 935): черновик и найденное на сайте; анкета остается в `brief`
    "company_profile_run": Rule(DELETE, "В", "запуски извлечения сведений о компании с сайта"),
    "company_profile_fact": Rule(DELETE, "В", "факты с цитатами, найденные на страницах сайта"),
    "company_profile_draft": Rule(DELETE, "В", "черновик «О компании»: тексты, ответы на вопросы"),
    "company_profile_change": Rule(DELETE, "В", "предложения изменений «О компании» и решения по ним"),
    "company_profile_confirm": Rule(DELETE, "В", "журнал подтверждений «О компании»: поля и источники, без значений"),
    "index_gate": Rule(DELETE, "Б", "калитка выпуска статей по индексации: пороги и итог расчета (#609)"),
    # проверка страниц в поиске (решение 1344)
    "page_watch": Rule(DELETE, "Б", "проверка страниц: согласие, запрет новых статей, итог последнего прохода"),
    "page_watch_page": Rule(DELETE, "Д", "состояние и показы страниц сайта в Google и Яндексе"),
    "search_problem": Rule(DELETE, "Д", "причины, по которым страниц нет в поиске, и находки нашей проверки"),
    "page_check": Rule(DELETE, "Д", "своя проверка страниц карты сайта: какие страницы не открылись поиску"),
    "page_watch_day": Rule(DELETE, "Д", "история долей страниц в индексе по дням"),
    "page_trial": Rule(DELETE, "Д", "проверки ссылок с контрольной группой: страницы и что прочитал Google"),
    "page_task": Rule(DELETE, "Б", "решения по слабым страницам"),
    "page_edit_setting": Rule(DELETE, "Б", "разрешение на правку вышедших страниц"),
    "page_edit": Rule(DELETE, "Б", "правки заголовков и описаний страниц и ссылки в тексте: было, стало, запрос"),
    "page_improve": Rule(DELETE, "Б", "улучшение страниц без человека: тексты, числа до и после, итог"),
    "page_lift": Rule(DELETE, "Б", "ссылки на страницы с мест 11-30: место, показы и клики до и после, итог"),
    "page_merge_batch": Rule(DELETE, "Б", "пачки объединения страниц: файлы, запрос в репозиторий сайта, итог"),
    "page_merge_item": Rule(DELETE, "Б", "объединение страниц: какая страница убрана, куда ведет, текст раздела"),
    # контрольные вопросы к нейросетям (Issue #658): панель, замеры, ответы, расходы клиента. Перед удалением суммы
    # расходов переходят в ai_probe_spend_past без клиента: общий лимит месяца не освобождается
    "ai_panel": Rule(DELETE, "Б", "панель вопросов к нейросетям"),
    "ai_panel_question": Rule(DELETE, "Б", "вопросы к нейросетям"),
    "ai_brand_alias": Rule(DELETE, "Б", "названия бренда для разбора ответов"),
    "ai_probe_run": Rule(DELETE, "Б", "замеры нейросетей"),
    "ai_probe_answer": Rule(DELETE, "Б", "ответы нейросетей"),
    "ai_probe_spend": Rule(DELETE, "Б", "расходы на замеры клиента"),
    # пакет услуги (Issue #601, миграция 0054): копия условий тарифа и остаток статей; деньги и метка продукта
    # остаются в оплатах (группа И), других договорных копий не храним (В2)
    "access_invite_provider": Rule(DELETE, "Г", "состояние доступа к аналитике"),
    "access_invite": Rule(DELETE, "Г", "ссылка подключения аналитики"),
    "service_activation": Rule(DELETE, "Б", "разрешение автопубликации"),
    "service_package": Rule(DELETE, "Б", "пакет услуги: условия и учет статей"),
    # история изменений тарифа (решение 945, миграция 0092): данные услуги клиента, как и пакет
    "service_package_event": Rule(DELETE, "Б", "история изменений тарифа клиента"),
    # В. Бриф
    "brief": Rule(DELETE, "В", "бриф"),
    "brief_export": Rule(ANONYMIZE, "В", "журнал выгрузок брифа: путь файла со slug"),
    # Г. Доступы и каналы: внешний отзыв до исполнения (deletion_revoke), строки удаляются здесь
    "connection": Rule(DELETE, "Г", "подключения Яндекса и Google (токены)"),
    "wp_credential": Rule(DELETE, "Г", "доступ WordPress"),
    "repo_access": Rule(DELETE, "Г", "доступ к репозиторию сайта"),
    "repo_blob_approval": Rule(DELETE, "Г", "решения по файлам репозитория статей: пути и blob SHA, без текста"),
    "tg_channel": Rule(DELETE, "Г", "канал Telegram клиента для анонсов"),
    "vk_channel": Rule(DELETE, "Г", "сообщество ВКонтакте клиента для анонсов: ключ сообщества"),
    "threads_channel": Rule(DELETE, "Г", "профиль Threads клиента для анонсов: токен профиля"),
    "channel_autopost": Rule(DELETE, "Г", "разрешения автоматических анонсов в каналах"),
    "post_call": Rule(DELETE, "Г", "призывы клиента в постах соцсетей"),
    "call_template": Rule(DELETE, "Г", "подписи постов, которые клиент сохранил"),
    "dzen_setup": Rule(DELETE, "Г", "подключение Дзена: метатег сайта и отметки клиента"),
    "dzen_repo_feed": Rule(DELETE, "Г", "лента Дзена в репозитории сайта: разрешение владельца и состояние файла"),
    "draft_version": Rule(DELETE, "Г", "просьбы клиента к черновикам постов и их версии"),
    "draft_picture": Rule(DELETE, "Г", "картинки постов и статей по описаниям клиента"),
    "picture_template": Rule(DELETE, "Г", "описания картинок, которые клиент сохранил"),
    "picture_prompt": Rule(DELETE, "Г", "промпты картинок, которые написал клиент"),
    "notify_chat": Rule(DELETE, "Г", "чаты Telegram"),
    "notify_link_code": Rule(DELETE, "Г", "коды привязки чатов"),
    "notify_message": Rule(DELETE, "Г", "сводки в Telegram"),
    "notify_report_message": Rule(DELETE, "Г", "тексты недельного отчета в Telegram: числа сайта (Issue 722)"),
    # Д. Аналитика
    "site_metric": Rule(DELETE, "Д", "числа Метрики, Вебмастера, Google"),
    "site_metric_history": Rule(DELETE, "Д", "история чисел по дням"),
    "site_speed_run": Rule(DELETE, "Д", "замеры скорости PageSpeed по страницам сайта"),
    "ai_bot_visit": Rule(DELETE, "Д", "визиты роботов нейросетей на блоге: агрегаты без адресов (Issue 611)"),
    "article_result": Rule(DELETE, "Д", "результаты статей"),
    "article_window": Rule(DELETE, "Д", "снимки вклада статей за период (#604)"),
    "article_window_page": Rule(DELETE, "Д", "числа статей в снимках вклада (#604)"),
    "article_reading_week": Rule(DELETE, "Д", "недели чтения статей: снимки контентной аналитики Метрики (#858)"),
    "social_post_stat": Rule(DELETE, "Д", "отклик на посты в соцсетях: просмотры, реакции, переходы (#1131)"),
    "article_reading_page": Rule(DELETE, "Д", "чтение каждой статьи по неделям: просмотры, прокрутка, дочтения (#858)"),
    "article_day": Rule(DELETE, "Д", "вклад статей по дням для своих дат (остаток #865)"),
    "article_day_page": Rule(DELETE, "Д", "числа статей во вкладе по дням (остаток #865)"),
    "sales_event": Rule(DELETE, "Д", "события и привязки заявки"),
    "audit_mail": Rule(DELETE, "Д", "почта в заявке и согласие на письма"),
    "sales_note": Rule(DELETE, "Д", "заметки сотрудников по заявке"),
    "audit_proposal": Rule(DELETE, "Д", "версии предложения по заявке"),
    "audit_report": Rule(DELETE, "Д", "отчеты бесплатного аудита клиента с контактом"),
    # Е. Статьи и публикации
    "article": Rule(DELETE, "Е", "статьи"),
    "article_variant": Rule(DELETE, "Е", "варианты статей для каналов"),
    "article_media": Rule(DELETE, "Е", "картинки статей: файлы и подписи (Issue 806)"),
    "publication": Rule(DELETE, "Е", "публикации"),
    # Ж. Журналы и служебное: журнал и входы поддержки сначала выгружаются в акт
    "audit_log": Rule(DELETE, "Ж", "журнал действий клиента"),
    "support_session": Rule(DELETE, "Ж", "входы поддержки в кабинет"),
    "deletion_request": Rule(KEEP_PROOF, "Ж", "заявка на удаление: даты и статус остаются, пометка стирается"),
    # И. Деньги (обязательное хранение, ссылка на заглушку клиента) и служебные таблицы finance: правила в
    # finance_db.DELETION_RULES_FINANCE (доступ к схеме finance только через finance_db, docs/ADMIN.md, раздел 3)
    # К. Служебные таблицы без данных клиента
    "admin_access": Rule(NOT_CLIENT_DATA, "К", "разделы админов"),
    "vk_reader_key": Rule(NOT_CLIENT_DATA, "К", "сервисный ключ ВКонтакте"),
    "threads_app": Rule(NOT_CLIENT_DATA, "К", "приложение Echo AI в Meta для Threads"),
    "platform_secret": Rule(NOT_CLIENT_DATA, "К", "ключи платформы"),
    "team_alert_chat": Rule(NOT_CLIENT_DATA, "К", "чат оповещений команды Echo AI (решение 1228)"),
    "bank_feed": Rule(NOT_CLIENT_DATA, "К", "токен банка компании и чат для сообщений о приходах (Issue #1595)"),
    "bank_income_seen": Rule(NOT_CLIENT_DATA, "К", "sha256 показанных поступлений, 60 дней (Issue #1595)"),
    "staff_chat": Rule(NOT_CLIENT_DATA, "К", "личный чат сотрудника для диагностики сайтов"),
    "staff_audit_send": Rule(NOT_CLIENT_DATA, "К", "просьбы сотрудников прислать отчет, живут вместе с отчетом"),
    "platform_setting": Rule(NOT_CLIENT_DATA, "К", "настройки платформы"),
    "publisher_guard": Rule(NOT_CLIENT_DATA, "К", "запрет публикатора после восстановления"),
    "restore_unaccepted": Rule(NOT_CLIENT_DATA, "К", "статьи, не принятые импортом при запрете: sha256 имени, "
                               "удаляются с данными клиента"),
    "content_import_mark": Rule(NOT_CLIENT_DATA, "К", "отметка последнего импорта статей: коммит, время, счетчик"),
    "job_health": Rule(NOT_CLIENT_DATA, "К", "итоги фоновых работ: время, счетчик, класс ошибки"),
    "audit_hit": Rule(NOT_CLIENT_DATA, "К", "HMAC адресов посетителей лендинга, сутки"),
    "password_attempt": Rule(NOT_CLIENT_DATA, "К", "неверные попытки пароля: HMAC адреса и IP, сутки"),
    "oauth_nonce": Rule(NOT_CLIENT_DATA, "К", "одноразовые значения входа"),
    "notify_tg_update": Rule(NOT_CLIENT_DATA, "К", "номера принятых обновлений Telegram"),
    "service_plan": Rule(NOT_CLIENT_DATA, "К", "справочник тарифов"),
    "ai_probe_spend_past": Rule(NOT_CLIENT_DATA, "К", "расходы замеров удаленных клиентов по дням, без клиента"),
    "ai_bot_collector": Rule(NOT_CLIENT_DATA, "К", "состояние службы echo-ai-bots: одна строка на платформу"),
}

DELETION_RULES.update({name: Rule(*rule) for name, rule in DELETION_RULES_FINANCE.items()})
# таблицы finance с правилом delete: их строки удаляет finance_db.delete_client_links
FINANCE_DELETE: tuple[str, ...] = tuple(sorted(n for n, r in DELETION_RULES_FINANCE.items() if r[0] == DELETE))

# Порядок удаления строк клиента в схеме public (правила сопоставления в finance удаляет finance_db): таблица
# раньше таблиц, на которые она ссылается (тест по метаданным).
# journal (audit_log, support_session) выгружается в акт до первого удаления: порядок внутри одной транзакции.
DELETE_ORDER: tuple[str, ...] = (
    "ai_bot_visit",
    "ai_brand_alias", "ai_probe_answer", "ai_probe_spend", "article_result", "article_search_day",
    "article_window_page", "article_window", "social_post_stat", "article_reading_page", "article_reading_week",
    "article_day_page", "article_day", "audit_log",
    "audit_proposal", "audit_mail", "sales_note", "sales_event", "audit_report",
    "brief", "client_blog", "company_profile_fact", "company_profile_run", "company_profile_draft",
    "company_profile_change", "company_profile_confirm",
    "connection", "index_gate", "page_watch", "page_watch_page", "page_watch_day", "page_trial", "page_task",
    "search_problem", "page_check",
    "page_merge_item", "page_merge_batch", "page_improve", "page_lift", "page_edit", "page_edit_setting",
    "indexnow_submission", "membership",
    "notify_link_code", "notify_message", "notify_report_message", "repo_access", "repo_blob_approval",
    "access_invite_provider", "access_invite", "service_activation", "service_package_event",
    "service_package", "tg_channel", "vk_channel", "threads_channel", "channel_autopost", "post_call", "call_template",
    "draft_version", "dzen_repo_feed", "dzen_setup", "picture_prompt", "picture_template",
    "site_baseline_item", "site_edit_event", "site_edit_setting", "site_setup_op", "site_setup",
    "google_site",
    "site_index_page", "site_index", "site_metric", "site_metric_history", "site_speed_run", "site_plan", "site_probe",
    "site_traffic_day", "site_traffic_state", "site_page_window", "site_page_day", "weekly_report_part",
    "weekly_signal", "monthly_report_part",
    "strategy",
    "strategy_topic_note", "strategy_topic_pin", "strategy_topic_review", "strategy_topic_veto", "strategy_topic_ymyl",
    "support_session", "search_split", "wm_query", "wm_snapshot", "wm_sync",
    "wp_credential",
    "yandex_qa_day", "yandex_qa_run",
    "ai_panel_question", "ai_probe_run", "notify_chat", "site_baseline", "site_edit", "strategy_topic_set",
    "ai_panel", "publication", "article_variant", "draft_picture", "article_media", "site", "article",
)

# Данные человека удаляются в этом порядке; app_user последним (остальные ссылки на него обнуляет SET NULL).
PERSON_ORDER: tuple[str, ...] = ("consent", "user_session", "user_totp", "email_challenge", "user_password",
                                 "access_grant", "app_user")


def rule(table: str) -> Rule:
    return DELETION_RULES[table]


@dataclass(frozen=True)
class Kept:
    columns: tuple  # колонки, где после исполнения еще есть сведения о клиенте или его id
    what: str
    why: str


# Что остается о клиенте после исполнения и почему (docs/DATA-DELETION.md, раздел 5.5). Перечень полный: прогон на копии
# базы (tests/test_client_delete_full.py) ищет след клиента во всех таблицах и сверяет его с этим словарем в обе стороны
REMAINS: dict[str, Kept] = {
    "client": Kept(("id",), "заглушка клиента: номер, дата удаления, название «Клиент удален ДАТА»",
                   "на нее ссылаются оплаты; имени, адреса сайта и контактов в ней нет"),
    "deletion_request": Kept(("client_id", "client_ref"), "заявка на удаление: даты, решение, итоги отзыва доступов",
                             "подтверждение, что просьба выполнена (приказ Роскомнадзора № 179), 3 года"),
    "platform_audit_log": Kept(
        ("detail", "object_id"),
        "журнал платформы: вид действия, дата, номер заглушки; у ввода оплат отметки без сведений о человеке; "
        "SHA-256 прежних адресов кабинета",
        "след действий команды и запрет выдать папку статей другому клиенту"),
    "brief_export": Kept(
        ("client_id", "client_ref"), "журнал передачи анкеты авторам: даты, названия полей, SHA-256 файла",
        "подтверждение, какие копии были переданы и должны быть удалены"),
    **{name: Kept(*kept) for name, kept in REMAINS_FINANCE.items()},
}
