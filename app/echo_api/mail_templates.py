"""Письма: данные, не логика. Из одного описания собираются две версии одного письма, текстовая и оформленная.

Письмо это тема и блоки: абзац P, код CODE, список ITEMS, кнопка BUTTON, сноска NOTE. Слова у версий одни и те же.
Отслеживания открытий нет: единственная картинка (значок) у всех одна, адрес без параметров.
"""
from html import escape
from typing import NamedTuple

from echo_api.mail import SUPPORT

P, CODE, ITEMS, BUTTON, NOTE = "p", "code", "items", "button", "note"

AUTO = "Письмо отправлено автоматически. Вопросы: ответьте на него или напишите на %s." % SUPPORT
WHY = "Вы получаете это письмо, потому что согласились на письма от Echo AI. Изменить выбор можно в «Уведомлениях»."
SITE = "https://echo-ai.tech"


class Link(NamedTuple):
    """Строка списка ITEMS со ссылкой в кабинет; path: адрес внутри кабинета."""
    text: str
    label: str
    path: str


class Letter(NamedTuple):
    subject: str
    text: str
    html: str


_INVITE_LOGIN = (
    (BUTTON, "Открыть кабинет", "{app_origin}/login"),
    (P, "Введите этот адрес почты: на него придет код для входа. Пароль не нужен. "
        "Если эта почта на Яндексе, можно войти и кнопкой «Войти через Яндекс ID»."),
)
_INVITE_NOTE = "Сама ссылка не дает доступа. Если вы не ожидали приглашения, ничего не делайте."
_REPORT_NOTE = "Если отчет просили не вы, ничего не делайте: других писем не будет."

TEMPLATES: dict[str, tuple] = {
    "test": ("Проверка почты Echo AI", (P, "Если вы читаете это письмо, отправка работает.")),
    # коды входа и привязки почты (решение 50): письмо по запросу самого человека, не рассылка
    "login_code": (
        "Код для входа в Echo AI: {code}",
        (CODE, "Ваш код для входа в кабинет Echo AI", "{code}"),
        (P, "Код действует 15 минут. Введите его в том же браузере, где запросили."),
        (NOTE, "Если вы не запрашивали код, ничего не делайте: без кода в кабинет не войти."),
    ),
    "link_code": (
        "Код для подтверждения почты в Echo AI: {code}",
        (P, "Этот адрес добавляют для входа в кабинет Echo AI."),
        (CODE, "Код подтверждения", "{code}"),
        (P, "Код действует 15 минут."),
        (NOTE, "Если это не вы, ничего не делайте: без кода адрес не добавится."),
    ),
    "email_changed": (
        "Почта для входа в Echo AI изменена",
        (P, "Адрес для входа в кабинет Echo AI только что заменили на другой, этот адрес больше не дает входа."),
        (P, "Если это сделали вы, ничего делать не нужно. Если нет, срочно сообщите поддержке Echo AI."),
    ),
    # пароль и способы входа (Issue #889): уведомление без ссылок и кодов, по действию самого человека
    "password_set": (
        "Для входа в Echo AI задан пароль",
        (P, "К вашему аккаунту Echo AI добавлен пароль: теперь войти можно по почте и паролю без письма. "
            "Остальные сеансы закрыты."),
        (P, "Если это сделали не вы, войдите по коду из письма, удалите пароль в настройках "
            "и сообщите поддержке Echo AI."),
    ),
    "password_changed": (
        "Пароль для входа в Echo AI изменен",
        (P, "Пароль вашего аккаунта Echo AI только что изменили. Остальные сеансы закрыты."),
        (P, "Если это сделали не вы, войдите по коду из письма, задайте новый пароль в настройках "
            "и сообщите поддержке."),
    ),
    "password_removed": (
        "Пароль для входа в Echo AI удален",
        (P, "Из вашего аккаунта Echo AI удален пароль: войти можно по коду из письма или через Яндекс ID."),
        (P, "Если это сделали не вы, срочно сообщите поддержке Echo AI."),
    ),
    "login_method_added": (
        "Добавлен вход в Echo AI через Яндекс ID",
        (P, "К вашему аккаунту Echo AI добавлен вход через Яндекс ID. Войти по этой почте можно, как раньше."),
        (P, "Если это сделали не вы, войдите по коду из письма, в настройках отвяжите Яндекс ID "
            "и сообщите поддержке Echo AI."),
    ),
    "login_method_removed": (
        "Способ входа в Echo AI отвязан",
        (P, "От вашего аккаунта Echo AI отвязан Яндекс ID: войти можно по этой почте. Остальные сеансы закрыты."),
        (P, "Если это сделали не вы, срочно сообщите поддержке Echo AI."),
    ),
    "email_unlinked": (
        "Почта отвязана от входа в Echo AI",
        (P, "Этот адрес только что отвязали от входа в кабинет Echo AI: войти по нему больше нельзя, пароль удален. "
            "Войти можно через Яндекс ID."),
        (P, "Если это сделали не вы, срочно сообщите поддержке Echo AI."),
    ),
    # решение 2109: повторного входа эти действия не требуют, владельцы проекта узнают о них сразу
    "repo_connected": (
        "Подключен репозиторий сайта: {site}",
        (P, "К проекту {site} в Echo AI подключили репозиторий {repo} на GitHub. "
            "Через него статьи {how}."),
        (P, "Если это сделали вы или сотрудник Echo AI, ничего делать не нужно. Если нет, выберите в кабинете проект "
            "{site}, отключите репозиторий в разделе «Подключения» и {end}"),
        (BUTTON, "Открыть «Подключения»", "{app_origin}/connect"),
    ),
    "repo_auto_merge": (
        "Включено автоматическое слияние: {site}",
        (P, "Для проекта {site} включили автоматическое слияние: Echo AI сам сливает свои запросы со статьями "
            "в репозиторий {repo} на GitHub, и статьи выходят на сайт без вас."),
        (P, "Если это сделали вы или сотрудник Echo AI, ничего делать не нужно. Если нет, выберите в кабинете проект "
            "{site}, нажмите «Выключить» в блоке «Автоматическое слияние» раздела «Подключения» "
            "и {end}"),
        (BUTTON, "Открыть «Подключения»", "{app_origin}/connect"),
    ),
    # Issue #2123: сайт ведет сотрудник, вошедший клиент подключения не меняет, поэтому вместо «отключите» кому написать
    "repo_connected_seat": (
        "К вашему сайту подключен репозиторий: {site}",
        (P, "К сайту {site} в Echo AI подключили репозиторий {repo} на GitHub: {how}."),
        (P, "Подключения ведет ваш менеджер Echo AI. Если вы об этом знаете или сами открыли доступ по его ссылке, "
            "ничего делать не нужно. Если вы этого не ждали, {end}"),
        (BUTTON, "Открыть кабинет", "{app_origin}/"),
    ),
    "repo_auto_merge_seat": (
        "Статьи будут выходить на сайт сами: {site}",
        (P, "Для сайта {site} включили автоматический выход статей: Echo AI сам добавляет готовые статьи "
            "в репозиторий {repo} на GitHub, и они появляются на сайте."),
        (P, "Подключения ведет ваш менеджер Echo AI. Если вы об этом знаете, ничего делать не нужно. "
            "Если вы этого не ждали, {end}"),
        (BUTTON, "Открыть кабинет", "{app_origin}/"),
    ),
    "admin_invite": (
        "Приглашение в команду Echo AI",
        (P, "Вас пригласили стать администратором в Echo AI. Приглашение действует 7 дней."),
        (BUTTON, "Открыть кабинет", "{app_origin}/"),
        (P, "Войдите с приглашенной учетной записью: по этому адресу почты или соответствующему Яндекс ID. "
            "Права появятся после подтвержденного входа."),
        (NOTE, _INVITE_NOTE),
    ),
    # приглашение клиента из раздела «Клиенты» админки (миграция 0083): письмо по действию админа, одно на приглашение,
    # повтор только кнопкой; ссылка не дает доступа, вход кодом на этот адрес
    "client_invite": (
        "Приглашение в Echo AI",
        (P, "Вас пригласили подключить {about} к Echo AI: сервис следит за видимостью сайта в поиске и нейросетях "
            "и готовит статьи."),
        *_INVITE_LOGIN,
        (P, "Дальше кабинет шаг за шагом покажет, что подключить. Приглашение действует до {until}."),
        (NOTE, _INVITE_NOTE),
    ),
    # вход клиента в кабинет, который завел сотрудник (Issue #1671, echo_api.client_seat)
    "client_seat": (
        "Ваш кабинет в Echo AI",
        (P, "Для вас открыт кабинет сайта {site} в Echo AI. Сайт ведет ваш менеджер, а вы видите результат "
            "и согласуете статьи."),
        *_INVITE_LOGIN,
        (P, "Приглашение действует до {until}."),
        (NOTE, _INVITE_NOTE),
    ),
    # отчет бесплатной диагностики по просьбе посетителя сайта (echo_api.lead_mail): одно письмо на заявку, не рассылка.
    # Во втором виде человек еще отметил советы и предложения: согласие действует после кнопки, второе письмо не шлем
    "audit_report": (
        "Echo AI: отчет о сайте {site}",
        (P, "Вы просили прислать полный отчет о сайте {site}. Он в файле PDF."),
        (BUTTON, "Скачать отчет", "{report}"),
        (NOTE, _REPORT_NOTE),
    ),
    "audit_report_news": (
        "Echo AI: отчет о сайте {site}",
        (P, "Вы просили прислать полный отчет о сайте {site}. Он в файле PDF."),
        (BUTTON, "Скачать отчет", "{report}"),
        (P, "Вы также согласились получать советы и предложения Echo AI. Подтвердите, что это ваша почта: "
            "без подтверждения писать не будем."),
        (BUTTON, "Подтвердить", "{confirm}"),
        (NOTE, _REPORT_NOTE),
    ),
    # письмо о том, что по проекту нужно действие (Issue #626, echo_api.client_mail): только тому, кто сам включил
    # письма в «Уведомлениях»; items это список строк, каждая приводится к одной строке
    "client_action": (
        "Echo AI: нужно ваше действие",
        (P, "Проект «{project}»."),
        (ITEMS, "items"),
        (BUTTON, "Открыть кабинет", "{app_origin}/"),
    ),
    # то же письмо, когда в нем только готовые отчеты (выключатель ECHO_REPORT_MAIL): действия от человека не нужно
    "client_report": (
        "Echo AI: готов отчет",
        (P, "Проект «{project}»."),
        (ITEMS, "items"),
        (BUTTON, "Открыть кабинет", "{app_origin}/"),
    ),
}

# Письма, от которых можно отказаться: без ссылки отписки они не собираются, остальные собираются только без нее.
OPTIONAL = frozenset({"client_action", "client_report"})


class UnknownTemplate(KeyError):
    pass


def _clean(value) -> str:
    """Значение подставляется в письмо одной строкой: переводы строк убираются (нет подмены тем и заголовков)."""
    return " ".join(str(value).split())[:200]


def _item(value, origin: str) -> str:
    if not isinstance(value, Link):
        return _clean(value)
    return "%s %s: %s" % (_clean(value.text), value.label, origin + value.path)


def _item_html(value, origin: str) -> str:
    if not isinstance(value, Link):
        return escape(_clean(value))
    return '%s <a href="%s" style="color:#2146e0;">%s</a>' % (
        escape(_clean(value.text)), escape(origin + value.path), escape(value.label))


_FONT = "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;"
_TEXT = _FONT + "font-size:16px;line-height:24px;color:#1d1d1f;"
_SMALL = _FONT + "font-size:13px;line-height:20px;color:#5e5e64;"


def _text_block(kind: str, args: tuple, values: dict) -> str:
    if kind == ITEMS:
        return "\n".join(values[args[0]])
    if kind in (CODE, BUTTON):
        return "%s: %s" % (args[0], args[1].format(**values))
    return args[0].format(**values)


def _html_block(kind: str, args: tuple, values: dict) -> str:
    """values уже экранированы."""
    if kind == ITEMS:
        rows = "".join(
            '<tr><td style="padding:12px 16px;%s%s">%s</td></tr>'
            % ("border-top:1px solid #e5e5ea;" if n else "", _TEXT, line) for n, line in enumerate(values[args[0]]))
        return ('<table role="presentation" width="100%%" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 '
                '20px;background:#f5f5f7;border-radius:10px;">%s</table>' % rows)
    words = escape(args[0]).format(**values)
    if kind == CODE:
        return ('<p style="margin:0 0 8px;%s">%s:</p><p style="margin:0 0 20px;padding:16px;background:#eef2ff;'
                'border-radius:10px;text-align:center;%sfont-size:32px;line-height:40px;font-weight:700;'
                'letter-spacing:6px;color:#1d1d1f;">%s</p>' % (_TEXT, words, _FONT, args[1].format(**values)))
    if kind == BUTTON:
        return ('<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:4px 0 20px;"><tr>'
                '<td bgcolor="#2146e0" style="border-radius:10px;"><a href="%s" style="display:inline-block;'
                'padding:13px 24px;%sfont-size:16px;line-height:22px;font-weight:600;color:#ffffff;'
                'text-decoration:none;">%s</a></td></tr></table>' % (args[1].format(**values), _FONT, words))
    return '<p style="margin:0 0 16px;%s">%s</p>' % (_SMALL if kind == NOTE else _TEXT, words)


def _page(subject: str, preview: str, body: str, footer: str, app_origin: str) -> str:
    """Верстка таблицей и стилями в строках: так письмо одинаково выглядит в Gmail, Яндексе, Mail.ru и Outlook."""
    return (
        '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="light"><meta name="supported-color-schemes" content="light">'
        '<title>{subject}</title></head>'
        '<body style="margin:0;padding:0;background:#f5f5f7;">'
        '<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{preview}</div>'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#f5f5f7"><tr>'
        '<td align="center" style="padding:24px 12px;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:560px;">'
        '<tr><td style="padding:0 4px 16px;"><table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>'
        '<td width="32" height="32" bgcolor="#2146e0" style="border-radius:8px;"><img src="{app_origin}/icon-192.png" '
        'width="32" height="32" alt="" style="display:block;border:0;border-radius:8px;"></td>'
        '<td style="padding-left:10px;{font}font-size:18px;line-height:32px;font-weight:700;color:#1d1d1f;">'
        'Echo AI</td>'
        '</tr></table></td></tr>'
        '<tr><td bgcolor="#ffffff" style="padding:28px 24px 12px;border:1px solid #e5e5ea;border-radius:14px;'
        'overflow-wrap:anywhere;word-break:break-word;">'
        '<h1 style="margin:0 0 16px;{font}font-size:22px;line-height:28px;font-weight:700;color:#1d1d1f;">'
        '{subject}</h1>'
        '{body}</td></tr>'
        '<tr><td style="padding:16px 4px 0;">{footer}</td></tr>'
        '</table></td></tr></table></body></html>'
    ).format(subject=subject, preview=preview, body=body, footer=footer, app_origin=app_origin, font=_FONT)


def render(name: str, app_origin: str, /, *, unsubscribe: str | None = None, **values) -> Letter:
    if name not in TEMPLATES or (unsubscribe is None) == (name in OPTIONAL):
        raise UnknownTemplate(name)
    subject, *blocks = TEMPLATES[name]
    origin = app_origin.rstrip("/")
    plain: dict = {"app_origin": origin}
    safe: dict = {"app_origin": escape(origin)}
    told: list[str] = []  # строки списка без ссылок: для первой строки письма в списке входящих
    for key, value in values.items():
        if key == "app_origin":
            continue
        if isinstance(value, list):
            told += [escape(_clean(v.text if isinstance(v, Link) else v)) for v in value]
            plain[key], safe[key] = [_item(v, origin) for v in value], [_item_html(v, origin) for v in value]
        else:
            plain[key] = _clean(value)
            safe[key] = escape(plain[key])
    why = [WHY] if unsubscribe else []
    try:
        title = subject.format(**plain)
        parts = [_text_block(b[0], b[1:], plain) for b in blocks]
        shown = [_html_block(b[0], b[1:], safe) for b in blocks]
        # значок с названием стоит над заголовком, а сам код крупно под ним
        heading = subject.removeprefix("Echo AI: ").split(":")[0]
        heading = escape(heading[:1].upper() + heading[1:]).format(**safe)
    except (KeyError, IndexError, ValueError) as e:
        raise UnknownTemplate("письмо %s: %s" % (name, type(e).__name__)) from None
    text = "\n\n".join([*parts, "\n".join([*why, *(["Отписаться: %s" % unsubscribe] if unsubscribe else []), AUTO])])
    links = '<a href="%s" style="color:#5e5e64;">echo-ai.tech</a>' % SITE
    if unsubscribe:
        links = '<a href="%s" style="color:#5e5e64;">Отписаться</a> &nbsp;·&nbsp; %s' % (escape(unsubscribe), links)
    footer = '<p style="margin:0 0 8px;%s">%s</p><p style="margin:0;%s">%s</p>' % (
        _SMALL, " ".join([*why, AUTO]), _SMALL, links)
    preview = " ".join(told) or _text_block(blocks[0][0], blocks[0][1:], safe)
    return Letter(title, text, _page(heading, preview, "".join(shown), footer, escape(app_origin.rstrip("/"))))
