"""Тексты писем: данные, не логика. Простой текст, без картинок и отслеживания открытий."""

# Строка про отключение уведомлений добавляется вместе с тумблером в настройках (до него писем не отправляем).
FOOTER = "\n\nЭто письмо отправлено автоматически."

TEMPLATES = {
    "test": ("Проверка почты Эхо", "Если вы читаете это письмо, отправка работает."),
    "connection_needs_action": (
        "Нужно переподключить Яндекс Метрику и Вебмастер",
        "Подключение к вашему аккаунту Яндекса перестало работать (права отозваны или истекли).\n"
        "Откройте кабинет и нажмите «Подключить заново»: {app_origin}/connect",
    ),
    # коды входа и привязки почты (решение 50): письмо по запросу самого человека, не рассылка
    "login_code": (
        "Код для входа в Эхо: {code}",
        "Ваш код для входа в кабинет Эхо: {code}\n"
        "Код действует 15 минут. Введите его в том же браузере, где запросили.\n"
        "Если вы не запрашивали код, ничего не делайте: без кода в кабинет не войти.",
    ),
    "link_code": (
        "Код для подтверждения почты в Эхо: {code}",
        "Этот адрес добавляют для входа в кабинет Эхо. Код подтверждения: {code}\n"
        "Код действует 15 минут.\n"
        "Если это не вы, ничего не делайте: без кода адрес не добавится.",
    ),
    "article_ready": (
        "Статья ждет вашего согласования",
        "Готова статья «{title}». Прочитайте и согласуйте или оставьте замечание: {app_origin}/",
    ),
}


class UnknownTemplate(KeyError):
    pass


def _clean(value) -> str:
    """Значение подставляется в письмо одной строкой: переводы строк убираются (нет подмены тем и заголовков)."""
    return " ".join(str(value).split())[:200]


def render(name: str, app_origin: str, /, **values) -> tuple[str, str]:
    if name not in TEMPLATES:
        raise UnknownTemplate(name)
    subject, body = TEMPLATES[name]
    values = {k: _clean(v) for k, v in values.items() if k != "app_origin"}
    values["app_origin"] = app_origin.rstrip("/")
    try:
        text = (body + FOOTER).format(**values)
        subject = subject.format(**values)
    except (KeyError, IndexError, ValueError) as e:
        raise UnknownTemplate("письмо %s: %s" % (name, type(e).__name__)) from None
    return subject, text
