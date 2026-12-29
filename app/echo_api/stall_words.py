"""Что нужно сделать, чтобы остановка у клиента снялась: слова для ежедневного списка, оповещения о застое и отборов
«Что стоит» и «Ждем клиента».

Шаги «Хода работы» названы результатом («Яндекс подключен»): в карточке рядом с галочкой это верно, а в списке
несделанного читается наоборот. Здесь то же дело словом действия («Подключить Яндекс»). Подходит и клиенту, и команде.
"""
# Точная причина важнее шага: (шаг, код). Код с уточнением после точки ищется целиком, затем без уточнения.
_BY_CODE = {
    ("yandex", "reconnect_metrika"): "Заново разрешить доступ к Метрике",
    ("yandex", "reconnect_webmaster"): "Заново разрешить доступ к Вебмастеру",
    ("yandex", "fix_metrika"): "Исправить подключение Метрики",
    ("yandex", "fix_webmaster"): "Исправить подключение Вебмастера",
    ("yandex", "pick_counter"): "Выбрать счетчик Метрики",
    ("yandex", "pick_host"): "Выбрать сайт в Вебмастере",
    ("yandex", "site_setup"): "Закончить настройку сайта",
    ("yandex", "setup_running"): "Проследить, чтобы настройка сайта закончилась",
    ("yandex", "tech_error_metrika"): "Разобраться с ошибкой Метрики",
    ("yandex", "tech_error_webmaster"): "Разобраться с ошибкой Вебмастера",
    ("yandex", "wait_first_data"): "Дождаться подтверждения прав в Вебмастере",
    ("data", "wait_first_data"): "Дождаться первых данных Яндекса",
    ("data", "check_counter"): "Проверить счетчик Метрики на сайте",
    ("data", "site_setup"): "Закончить настройку сайта",
    ("site_study", "no_pages"): "Дочитать страницы сайта",
    ("site_study", "plan_failed_address"): "Проверить адрес сайта",
    ("company", "draft_unread_address"): "Проверить адрес сайта",
    ("company", "draft_ready"): "Подтвердить сведения о компании",
    ("company", "draft_gaps"): "Дополнить и подтвердить сведения о компании",
    ("company", "draft_pending"): "Дождаться, пока соберутся сведения о компании с сайта",
    ("company", "draft_unread"): "Заполнить сведения о компании: сайт не открылся",
    ("company", "not_approved"): "Подтвердить сведения о компании",
    ("company", "pii"): "Убрать персональные данные из брифа",
    ("company", "deletion"): "Решить по заявке на удаление данных",
    ("strategy", "review_limit"): "Проверить тариф и объем статей",
    ("strategy", "review_review_left"): "Решить по темам «нужна проверка»",
    ("publish_channel", "publish_unknown"): "Проверить подключение публикации",
    ("publish_channel", "publish_error"): "Обновить доступ в «Подключении блога»",
    ("publish_channel", "publish_error.place_conflict"): "Уточнить, где выходят статьи",
    ("publish_channel", "publish_error.engine_unknown"): "Уточнить, на чем сделан сайт",
    ("publish_channel", "publish_error.engine_changed"): "Уточнить, на чем сделан сайт",
    ("publish_channel", "publish_developer_pending"): "Закончить подключение публикации у помощника",
    ("publish_channel", "publish_action_required.place_unknown"): "Выбрать, где выходят статьи",
    ("publish_channel", "publish_action_required.format_confirm"): "Подтвердить формат статей",
    ("publish_channel", "publish_action_required.format_article"): "Нужна одна статья на сайте клиента",
    ("publish_channel", "publish_team_pending.format_pending"): "Подтвердить формат статей",
    ("published", "paused_client"): "Снять паузу публикаций",
    ("published", "paused_admin"): "Снять паузу публикаций",
    ("published", "manual_pending"): "Выложить статью вручную",
    ("published", "limit_zero"): "Поднять дневной предел публикаций",
    ("published", "baseline_missing"): "Снять исходный срез сайта",
    ("published", "baseline_unsealed"): "Зафиксировать исходный срез сайта",
    ("published", "restore_hold"): "Сверить публикации после восстановления базы",
    ("published", "work_access"): "Вернуть допуск к работе",
    ("published", "tariff_hold"): "Проверить тариф: он держит готовую статью",
    ("published", "auto_publish_blocked"): "Разобраться, почему выпуск не разрешен",
    ("published", "approved_no_publication"): "Проверить, почему статья не встала в очередь",
    ("published", "nothing_approved"): "Подготовить статью к согласованию",
    ("published", "publish_problem"): "Разобрать сбой публикации",
    ("published", "waiting_client_approval"): "Согласовать статью",
    ("published", "waiting_site_merge"): "Принять статью на стороне сайта",
    ("published", "revision_requested"): "Доработать статью",
}
# Уточнение у публикации называет дело само, при любом коде перед ним
_BY_REASON = {
    "dns_pending": "Добавить запись домена для блога",
    "blog_dns": "Исправить запись домена для блога",
    "blog_address": "Подготовить адрес блога",
}
_BY_WHO = {
    ("service", "client"): "Включить сайт в кабинете",
    ("yandex", "client"): "Подключить Яндекс",
    ("strategy", "client"): "Собрать стратегию в кабинете",
    ("plan", "client"): "Согласовать план месяца",
    ("publish_channel", "client"): "Пройти «Подключение блога»",
}
_BY_STEP = {
    "service": "Решить, продолжаем ли работу",
    "site": "Добавить сайт",
    "yandex": "Закончить подключение Яндекса",
    "data": "Проверить сбор данных Яндекса",
    "site_study": "Разобраться, почему сайт не проверился",
    "company": "Заполнить анкету о компании",
    "package": "Назначить тариф",
    "strategy": "Подготовить стратегию",
    "plan": "Собрать план месяца",
    "handoff": "Передать план в подготовку статей",
    "articles": "Написать статьи",
    "publish_channel": "Подключить публикацию на сайт",
    "published": "Выпустить статью",
}
UNKNOWN = "Починить расчет хода работы"


def todo(step: str, who: str | None, code: str | None) -> str:
    code = code or ""
    head, _, reason = code.partition(".")
    return (_BY_CODE.get((step, code)) or (_BY_REASON.get(reason) if step == "publish_channel" else None)
            or _BY_CODE.get((step, head)) or _BY_WHO.get((step, who or "")) or _BY_STEP.get(step) or UNKNOWN)
