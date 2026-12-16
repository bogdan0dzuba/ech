"""Боевые адаптеры публикатора по подключениям клиента (Issue #226, #513, решения 38, 47, 76, 91, 120).

Подключен один канал `site`, у клиента ровно одна площадка за раз:
1. WordPress (пароль приложения из кабинета, `wp_credentials.load`), если у клиента движок сайта `wordpress` и подключение
   WordPress не отключено (статус `active` или `needs_action`). Пока доступ действует, отдается он, как и раньше.
2. Иначе блог на поддомене (`blog.blog_channel_for`: включен, владение именем подтверждено, имя согласовано с адресом сайта).
3. Иначе `None`: у публикатора это счетчик `no_adapter`, строки остаются в очереди.
Если у клиента и WordPress, и блог, побеждает WordPress: это подключение по API в сам сайт клиента (решение 43: блог путь для
сайтов без записи), поведение клиентов WordPress не меняется. Подключение WordPress в статусе `needs_action` (проверка
доступа не прошла, возможно временно) блог НЕ заменяет: адаптера нет, строки ждут, а не уходят молча в другую площадку;
блогу канал отдает только отключение WordPress (статус `revoked`: клиент отключил доступ в кабинете или сменился адрес сайта). Смену площадки у
строки с попыткой решает человек (`target_changed`, `target_changed_since_attempt`): назначения `wordpress:...` и `blog:...`
разные. Telegram и Тильда (условия этапа 3 не закрыты) сюда не подключены и получают `None`.

Правила:
- Ошибки ключа (`CryptoError`, `KeyUnavailable`) не превращаются в «нет доступа»: публикатор записывает сбой клиента в журнал
  службы (`client_error:<тип>`), строки не трогаются, остальные клиенты идут дальше.
- Адрес, не прошедший проверку адаптера (`ValueError`), дает `None`: запросов на сайт нет (блог на его место не встает).
- Пароль и адрес (и имя блога) не попадают в сообщения: исключение адаптера и `repr` доступа их скрывают.
"""
from sqlalchemy import select

from echo_api import wp_credentials
from echo_api.blog import blog_channel_for
from echo_api.models import Site

from .channels import WordPressChannel
from .wordpress import WordPressAdapter

CHANNEL_SITE = "site"


class LiveSource:
    """`get(db, client_id, channel)` для Publisher: адаптер канала или None."""

    def __init__(self, marker_secret: bytes, *, adapter_factory=None):
        """marker_secret: ECHO_MARKER_SECRET (marker_secret_from_env). adapter_factory(creds) нужен тестам (поддельный сайт)."""
        if not isinstance(marker_secret, bytes) or not marker_secret:
            raise ValueError("marker_secret: ожидаются bytes из ECHO_MARKER_SECRET")
        self._secret = marker_secret
        self._factory = adapter_factory or (lambda creds: WordPressAdapter(creds, marker_secret=marker_secret))

    def get(self, db, client_id, channel):
        if channel != CHANNEL_SITE:
            return None
        engine = db.scalar(select(Site.engine).where(Site.client_id == client_id))
        row = wp_credentials.get(db, client_id)
        if row is not None and row.status != "revoked":
            # подключение WordPress есть: блог его не подменяет (решение 120), даже если движок сайта при новой пробе
            # определился иначе (unknown, другой движок): тогда ждем, а не отправляем на поддомен
            return self._wordpress(db, client_id) if engine == "wordpress" else None
        return blog_channel_for(db, client_id)

    def _wordpress(self, db, client_id):
        loaded = wp_credentials.load(db, client_id)
        if loaded is None:
            return None
        creds, can_reconcile = loaded
        try:
            adapter = self._factory(creds)
        except ValueError:  # адрес не годится (не https, IP, порт): запросов не будет
            return None
        return WordPressChannel(adapter, creds.site_url, auto_reconcile=can_reconcile)


def site_target(db, client_id) -> dict:
    """Есть ли у клиента площадка для канала `site`, как ее выбирает `LiveSource.get`, но без обращения к сайту и ключей.

    Для кабинета (Issue #574): статья в расписании «выйдет» только при рабочей площадке. Ответ: ready; kind (wordpress или
    blog: чем должен быть доступ у этого сайта); reason (None, no_access: доступа и блога нет, needs_attention: проверка доступа
    WordPress не прошла или он относится к другому адресу, engine_unknown: подключение WordPress есть, а движок сайта не
    определен, engine_changed: подключение WordPress есть, а движок сайта другой известный, публикатор ждет)."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    engine = site.engine if site is not None else None
    row = wp_credentials.get(db, client_id)
    if row is not None and row.status != "revoked":
        if engine != "wordpress":
            reason = "engine_unknown" if engine in (None, "unknown") else "engine_changed"
            return {"ready": False, "kind": "blog", "reason": reason}
        # то же условие, что у wp_credentials.load: действующий доступ к текущему сайту клиента
        if row.status == "active" and wp_credentials.same_site(row.site_url, site.url):
            return {"ready": True, "kind": "wordpress", "reason": None}
        return {"ready": False, "kind": "wordpress", "reason": "needs_attention"}
    if blog_channel_for(db, client_id) is not None:
        return {"ready": True, "kind": "blog", "reason": None}
    return {"ready": False, "kind": "wordpress" if engine == "wordpress" else "blog", "reason": "no_access"}
