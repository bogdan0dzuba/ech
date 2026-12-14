"""Боевые адаптеры публикатора по подключениям клиента (Issue #226, решения 38, 47, 76, 83).

Сейчас подключен один канал: `site` на WordPress (пароль приложения из кабинета, `wp_credentials.load`). Остальные площадки
(Тильда, Telegram, блог на поддомене) сюда не подключены и получают `None`: у публикатора это счетчик `no_adapter`, строки
остаются в очереди. Подключать их по одной отдельными PR с двумя независимыми проверками.

Правила:
- Адаптер отдается только у клиента с движком сайта `wordpress` и действующим доступом (`load` сам проверяет статус
  `active`, совпадение хоста доступа с сайтом клиента и расшифровку пароля).
- Ошибки ключа (`CryptoError`, `KeyUnavailable`) не превращаются в «нет доступа»: публикатор записывает сбой клиента в журнал
  службы (`client_error:<тип>`), строки не трогаются, остальные клиенты идут дальше.
- Адрес, не прошедший проверку адаптера (`ValueError`), дает `None`: запросов на сайт нет.
- Пароль и адрес не попадают в сообщения: исключение адаптера и `repr` доступа их скрывают.
"""
from sqlalchemy import select

from echo_api import wp_credentials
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
        if engine != "wordpress":
            return None
        loaded = wp_credentials.load(db, client_id)
        if loaded is None:
            return None
        creds, can_reconcile = loaded
        try:
            adapter = self._factory(creds)
        except ValueError:  # адрес не годится (не https, IP, порт): запросов не будет
            return None
        return WordPressChannel(adapter, creds.site_url, auto_reconcile=can_reconcile)
