"""Боевые адаптеры публикатора по подключениям клиента (Issue #226, #513, решения 38, 47, 76, 91, 120).

Подключен один канал `site`, у клиента ровно одна площадка за раз:
1. WordPress (пароль приложения из кабинета, `wp_credentials.load`), если у клиента движок сайта `wordpress` и подключение
   WordPress не отключено (статус `active` или `needs_action`). Пока доступ действует, отдается он, как и раньше.
2. Иначе репозиторий сайта (решение 131, `repo_access.load`): доступ `active`, формат подтвержден админом и адрес статьи на
   хосте текущего сайта -> `RepoChannel` (PR со статьей, состояние `awaiting` до слияния). Доступ в `needs_action` или без
   подтвержденного формата -> `None`: строки ждут и не уходят молча в блог. Явный доступ к репозиторию сильнее движка,
   определенного пробой (статический сайт проба видит как `unknown`).
3. Иначе блог на поддомене (`blog.blog_channel_for`: включен, владение именем подтверждено, имя согласовано с адресом сайта).
4. Иначе `None`: у публикатора это счетчик `no_adapter`, строки остаются в очереди.
Ответ клиента «где выходят статьи» (решение 768, `site.blog_place`) не выбирает канал, а запрещает спорящий с ним:
`place_conflict`. Репозиторий при ответе «На поддомене» или «Блога пока нет» и блог на поддомене при ответе «В разделе
моего сайта» не используются (`None`, строки ждут), пока клиент не отключит лишний канал или не поменяет ответ. Кабинет
такой ответ не принимает (409 `blog_active`, `repo_active`), а блог и репозиторий не подключает при спорящем ответе; правило
здесь страхует от старой вкладки и гонки двух запросов.
Тильда (Issue #807, docs/TILDA-PUBLISHER.md): если админ Echo AI подключил у клиента проект Тильды (`site.tilda_project_id`),
движок сайта Тильда и клиент ответил «В разделе моего сайта» (`blog_place` path, `blog_url`), отдается `TildaChannel`: наша
учетка соавтора импортирует запись в поток через браузер, итог `awaiting`, «вышла» ставит живая проверка публичной страницы.
Без настроенной на сервере учетки (`TildaChannelFactory.from_env`, ключ сессии, пути) адаптера нет, строки ждут. Тильда
идет сразу после WordPress и раньше репозитория: у одного клиента второй доступ к репозиторию вместе с Тильдой это ошибка
подключения (`None`, строки ждут).
Если у клиента и WordPress, и блог, побеждает WordPress: это подключение по API в сам сайт клиента (решение 43: блог путь для
сайтов без записи), поведение клиентов WordPress не меняется. Подключение WordPress в статусе `needs_action` (проверка
доступа не прошла, возможно временно) блог НЕ заменяет: адаптера нет, строки ждут, а не уходят молча в другую площадку;
блогу канал отдает только отключение WordPress (статус `revoked`: клиент отключил доступ в кабинете или сменился адрес сайта). Смену площадки у
строки с попыткой решает человек (`target_changed`, `target_changed_since_attempt`): назначения `wordpress:...` и `blog:...`
разные. Канал `tg` (Telegram) идет отдельной веткой: общий бот Echo AI в канале клиента (`tg_channel`, Issue #109).
Нет подключения или Telegram не принял токен бота (`getMe`, один раз на запуск): `None`, строки ждут.

Публикатор сверяет выбор еще раз перед захватом и отправкой (`still_current`, решение 1429): способ сменился, строка ждет.

Правила:
- Ошибки ключа (`CryptoError`, `KeyUnavailable`) не превращаются в «нет доступа»: публикатор записывает сбой клиента в журнал
  службы (`client_error:<тип>`), строки не трогаются, остальные клиенты идут дальше.
- Адрес, не прошедший проверку адаптера (`ValueError`), дает `None`: запросов на сайт нет (блог на его место не встает).
- Пароль и адрес (и имя блога) не попадают в сообщения: исключение адаптера и `repr` доступа их скрывают.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import (
    client_rows,
    crypto,
    github_app,
    repo_access,
    tg_channel,
    threads_access,
    vk_access,
    wp_credentials,
)
from echo_api.blog import blog_channel_for
from echo_api.config import get_settings
from echo_api.models import Site
from echo_api.publishers.tilda_config import TildaConfigError
from echo_api.telegram_publisher import OK as TELEGRAM_OK
from echo_api.telegram_publisher import TelegramApi, TelegramConfig, TelegramError

from . import live_page
from .channels import TelegramChannel, WordPressChannel, wordpress_target
from .github_repo import GitHubClient, RepoChannel
from .threads_channel import ThreadsChannel
from .vk_channel import VkChannel
from .wordpress import WordPressAdapter

CHANNEL_SITE = "site"
CHANNEL_TG = "tg"
CHANNEL_VK = "vk"
CHANNEL_THREADS = "threads"


def place_conflict(place: str | None, kind: str) -> bool:
    """Одно правило для публикатора и кабинета (решение 768): действующий канал `kind` (repo, blog) спорит с ответом
    клиента `place`. Раздел сайта (`path`) исключает блог на поддомене; поддомен и «блога нет» исключают репозиторий
    сайта. WordPress ответ не меняет: у сайта на WordPress вопроса нет."""
    return (kind == "blog" and place == "path") or (kind == "repo" and place in ("subdomain", "none"))


def _place(db, client_id) -> str | None:
    return db.scalar(select(Site.blog_place).where(Site.client_id == client_id))


_NO_TILDA = object()


def tilda_reason(site: Site, repo_state: str) -> str | None:
    """Что видят кабинет и админка: `tilda_blocker` или `server_pending` (публикатор учетку видит сам, API нет: без
    ECHO_TILDA_SERVER=on «выйдет» не обещаем). Одно правило для `site_target` и маршрута админки."""
    reason = tilda_blocker(site, repo_state)
    if reason is None and not get_settings().tilda_server:
        return "server_pending"
    return reason


def tilda_blocker(site: Site, repo_state: str) -> str | None:
    """Почему у клиента с подключенной Тильдой канал не работает (одно правило для публикатора и кабинета), или None.
    engine_changed: движок сайта не Тильда; place_unknown: клиент не ответил, где выходят статьи; place_conflict: ответил
    «на поддомене» или «блога нет», а Тильда подключена; needs_attention: одновременно подключен доступ к репозиторию сайта."""
    if site.engine != "tilda":
        return "engine_changed"
    if site.blog_place is None:
        return "place_unknown"
    if site.blog_place in ("subdomain", "none"):
        return "place_conflict"
    # blog_place path без blog_url база не допускает (ck_site_blog_url_path), отдельной причины для него нет
    if repo_state != "none":
        return "needs_attention"
    return None


class LiveSource:
    """`get(db, client_id, channel)` для Publisher: адаптер канала или None."""

    def __init__(self, marker_secret: bytes, *, adapter_factory=None, github_transport=None, live_check=None,
                 tilda_factory=None, tilda_notify=None, telegram_transport=None, vk_transport=None,
                 threads_transport=None):
        """marker_secret: ECHO_MARKER_SECRET (marker_secret_from_env). adapter_factory(creds) нужен тестам (поддельный сайт),
        github_transport (httpx) и live_check(url) тоже: поддельный GitHub и поддельная страница.
        tilda_factory: вызов без аргументов, дающий TildaChannelFactory или None (нет учетки); по умолчанию настройка из
        окружения службы (`TildaChannelFactory.from_env`), tilda_notify: оповещение владельцу для каналов Тильды."""
        if not isinstance(marker_secret, bytes) or not marker_secret:
            raise ValueError("marker_secret: ожидаются bytes из ECHO_MARKER_SECRET")
        self._secret = marker_secret
        self._factory = adapter_factory or (lambda creds: WordPressAdapter(creds, marker_secret=marker_secret))
        self._gh_transport = github_transport
        self._tg_transport = telegram_transport
        self._vk_transport = vk_transport
        self._threads_transport = threads_transport
        self._tg_bot_ok: bool | None = None  # отвечает ли общий бот: проверяется один раз на запуск
        self._live_check = live_check or (lambda url: live_page.check(url))
        self._tilda_factory_fn = tilda_factory
        self._tilda_notify = tilda_notify
        self._tilda_cached = False
        self._tilda_factory = None

    def get(self, db, client_id, channel):
        if channel == CHANNEL_TG:
            return self._telegram(db, client_id)
        if channel == CHANNEL_VK:
            return self._vk(db, client_id)
        if channel == CHANNEL_THREADS:
            return self._threads(db, client_id)
        if channel != CHANNEL_SITE:
            return None
        engine = db.scalar(select(Site.engine).where(Site.client_id == client_id))
        row = wp_credentials.get(db, client_id)
        if row is not None and row.status != "revoked":
            # подключение WordPress есть: блог его не подменяет (решение 120), даже если движок сайта при новой пробе
            # определился иначе (unknown, другой движок): тогда ждем, а не отправляем на поддомен
            return self._wordpress(db, client_id) if engine == "wordpress" else None
        tilda = self._tilda(db, client_id)
        if tilda is not _NO_TILDA:  # Тильда подключена админом: ждем или отдаем канал, репозиторий и блог не подставляем
            return tilda
        repo_state = repo_access.state(db, client_id)
        if repo_state != "none" and place_conflict(_place(db, client_id), "repo"):
            return None  # клиент выбрал блог на поддомене, а доступ к репозиторию не отключен: ждем, PR не открываем
        if repo_state == "active":
            return self._repo(db, client_id)
        if repo_state != "none":  # needs_action, no_format: ждем человека, блог не подставляем
            return None
        blog = blog_channel_for(db, client_id)
        if blog is not None and place_conflict(_place(db, client_id), "blog"):
            return None  # клиент ставит статьи в раздел сайта сам, а блог не выключен: дубль на двух адресах не делаем
        return blog

    def still_current(self, db, client_id, channel, adapter) -> bool:
        """Тот ли это способ, который `get` выбрал бы сейчас: адаптер открывают в начале прохода, а клиент мог за это
        время выключить блог, сменить имя, площадку или ответ «где выходят статьи» (решение 1429). Без сети и ключей.
        Анонсы (`tg`, `vk`) сверяет `crosspost.allows`."""
        return channel != CHANNEL_SITE or adapter.target() == current_target(db, client_id)

    def _tilda_factory_get(self):
        """Фабрика каналов Тильды один раз на запуск: None, если учетка на сервере не настроена."""
        if not self._tilda_cached:
            self._tilda_cached = True
            try:
                if self._tilda_factory_fn is not None:
                    self._tilda_factory = self._tilda_factory_fn()
                else:
                    from .channels import TildaChannelFactory

                    self._tilda_factory = TildaChannelFactory.from_env(self._tilda_notify or (lambda _m: False))
            except TildaConfigError:
                self._tilda_factory = None  # без учетки Тильды адаптера нет, строки ждут (причина в окружении службы)
        return self._tilda_factory

    def _tilda(self, db, client_id):
        """_NO_TILDA: у клиента Тильда не подключена. Иначе канал или None (ждем): условия те же, что в site_target."""
        site = db.scalar(select(Site).where(Site.client_id == client_id))
        if site is None or site.tilda_project_id is None:
            return _NO_TILDA
        if tilda_blocker(site, repo_access.state(db, client_id)) is not None:
            return None
        factory = self._tilda_factory_get()
        if factory is None:
            return None
        try:
            return factory.channel(site.tilda_project_id, site.tilda_feed_url, client_id, public_base=site.blog_url)
        except TildaConfigError:  # адрес потока не годится или проект уже у другого клиента: статьи не уходят
            return None

    def _telegram(self, db, client_id):
        """Канал `tg`: общий бот в канале клиента (tg_channel, Issue #109). Нет действующего подключения: None, строки
        канала ждут (pending), а не уходят куда-то еще. Токен бота один на всех: отозванный токен дал бы отказ каждому
        клиенту, поэтому до первой отправки `getMe`. Сбой ключа идет наружу, как у остальных каналов."""
        loaded = tg_channel.load(db, client_id)
        if loaded is None:
            return None
        bind = db.get_bind()
        chat_id = loaded.chat_id

        def on_access_problem(reason: str, sent_at) -> None:
            if reason == "token_invalid":  # общий бот: в этом запуске не берем строки и остальных клиентов
                self._tg_bot_ok = False
                return
            with Session(bind=bind) as own:  # отдельная сессия: транзакция публикатора не фиксируется отметкой доступа
                tg_channel.mark_problem(own, client_id, chat_id, reason, sent_at)

        try:
            api = TelegramApi(TelegramConfig(loaded.token), self._tg_transport)
            if self._tg_bot_ok is None:
                self._tg_bot_ok = api.call("getMe", {}).kind == TELEGRAM_OK
            if not self._tg_bot_ok:
                return None
            return TelegramChannel(api, chat_id, self._secret, on_access_problem=on_access_problem)
        except (ValueError, TelegramError):  # id или секрет не того вида: запросов не будет
            return None

    def _vk(self, db, client_id):
        """Канал `vk`: стена сообщества клиента (vk_access, Issue #1131). Нет действующего ключа: None, строки ждут."""
        row, bind = vk_access.get(db, client_id), db.get_bind()
        blob = row.token_enc if row is not None else None

        def on_access_problem(reason: str) -> None:
            with Session(bind=bind) as own:
                vk_access.mark_problem(own, client_id, blob, reason)

        try:
            loaded = vk_access.load(row)
        except crypto.KeyUnavailable:  # нет ключа шифрования: сбой сервера, доступ клиента ни при чем
            raise
        except crypto.CryptoError:  # строка не читается: остальные каналы клиента, и прежде всего сайт, работают
            on_access_problem("key_invalid")
            return None
        if loaded is None:
            return None
        try:
            return VkChannel(loaded.group_id, loaded.token, self._secret, transport=self._vk_transport,
                             on_access_problem=on_access_problem)
        except ValueError:  # ключ или секрет не того вида: запросов не будет
            return None

    def _threads(self, db, client_id):
        """Канал `threads`: профиль клиента (threads_access, Issue #1133). Нет действующего токена: None, строки ждут."""
        row, bind = threads_access.get(db, client_id), db.get_bind()
        blob = row.token_enc if row is not None else None

        def on_access_problem(reason: str) -> None:
            with Session(bind=bind) as own:
                threads_access.mark_problem(own, client_id, blob, reason)

        def allowed() -> bool:
            with Session(bind=bind) as own:
                return threads_access.may_post(own, client_id, blob)

        try:
            loaded = threads_access.load(row)
        except crypto.KeyUnavailable:
            raise
        except crypto.CryptoError:  # строка не читается: остальные каналы клиента работают
            on_access_problem("token_invalid")
            return None
        if loaded is None:
            return None
        try:
            return ThreadsChannel(loaded.user_id, loaded.username, loaded.token, self._secret,
                                  transport=self._threads_transport, on_access_problem=on_access_problem, allowed=allowed)
        except ValueError:  # токен или секрет не того вида: запросов не будет
            return None

    def _repo(self, db, client_id):
        bind = db.get_bind()

        def mark(repo: str, reason: str) -> None:
            # отдельная сессия: транзакция публикатора не фиксируется отметкой доступа
            with Session(bind=bind) as own:
                repo_access.mark_problem(own, client_id, repo, reason)

        try:
            loaded = repo_access.load(db, client_id)
        except github_app.AppError as e:
            # доступ через GitHub App: ключ установки не выпущен. Установку удалили, репозиторий убрали или установку
            # приостановили: доступ needs_action (клиент видит причину); временный сбой: строки ждут следующего прохода
            if e.permanent:
                row = repo_access.get(db, client_id)
                if row is not None and row.repo:
                    mark(row.repo, e.code)
            return None
        if loaded is None:
            return None
        repo = loaded.repo

        def on_access_problem(reason: str) -> None:
            if loaded.installation_id is not None:
                github_app.get_gateway().forget(loaded.installation_id)  # отказ этим ключом: следующий проход выпустит новый
            mark(repo, reason)

        try:
            client = GitHubClient(loaded.token, repo, transport=self._gh_transport)
        except ValueError:  # токен или имя не того вида: запросов не будет
            return None
        try:
            return RepoChannel(client, loaded.fmt, marker_secret=self._secret, live_check=self._live_check,
                               on_access_problem=on_access_problem, auto_merge=loaded.auto_merge,
                               app_rules=loaded.installation_id is not None,
                               trust_no_rules_plan=loaded.merge_unenforced)
        except ValueError:
            client.close()
            return None

    def _wordpress(self, db, client_id):
        loaded = wp_credentials.load(db, client_id)
        if loaded is None:
            return None
        creds, can_reconcile, section_id = loaded
        try:
            adapter = self._factory(creds)
        except ValueError:  # адрес не годится (не https, IP, порт): запросов не будет
            return None
        return WordPressChannel(adapter, creds.site_url, auto_reconcile=can_reconcile,
                                section_id=section_id)


def site_target(db, client_id) -> dict:
    """Есть ли у клиента площадка для канала `site`, как ее выбирает `LiveSource.get`, но без обращения к сайту и ключей.

    Для кабинета (Issue #574): статья в расписании «выйдет» только при рабочей площадке. Ответ: ready; kind (wordpress, repo, tilda
    или blog: чем должен быть доступ у этого сайта; repo это PR в репозиторий сайта, решение 131); reason (None, no_access:
    доступа и блога нет, needs_attention: проверка доступа WordPress или репозитория не прошла или доступ относится к другому адресу,
    format_pending: доступ к репозиторию есть, а формат статьи еще не подтвержден (чей ход: `repo_access.format_wait`), engine_unknown: подключение WordPress есть, а движок сайта не
    определен, engine_changed: подключение WordPress есть, а движок сайта другой известный, публикатор ждет; place_unknown:
    клиент не ответил, где выходят статьи; manual_section: статьи выходят в разделе сайта, куда ставит их сам клиент;
    place_conflict: подключенный канал kind спорит с ответом клиента, `place_conflict`, публикатор ждет; server_pending: у Тильды
    учетка на сервере еще не объявлена выключателем ECHO_TILDA_SERVER=on, кабинет выход не обещает)."""
    site = client_rows.one(db, Site, client_id)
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
    place = site.blog_place if site is not None else None
    repo_state = repo_access.state(db, client_id)
    if site is not None and site.tilda_project_id is not None:  # Тильда подключена админом (Issue #807): как в LiveSource.get
        reason = tilda_reason(site, repo_state)
        return {"ready": reason is None, "kind": "tilda", "reason": reason}
    if repo_state != "none" and place_conflict(place, "repo"):
        return {"ready": False, "kind": "repo", "reason": "place_conflict"}
    if repo_state == "active":
        return {"ready": True, "kind": "repo", "reason": None}
    if repo_state == "no_format":  # доступ есть, формат статьи еще не подтвердил админ: клиенту делать нечего
        return {"ready": False, "kind": "repo", "reason": "format_pending"}
    if repo_state != "none":  # needs_action: то же, что у LiveSource.get
        return {"ready": False, "kind": "repo", "reason": "needs_attention"}
    if blog_channel_for(db, client_id) is not None:
        if place_conflict(place, "blog"):
            return {"ready": False, "kind": "blog", "reason": "place_conflict"}
        return {"ready": True, "kind": "blog", "reason": None}
    kind = {"wordpress": "wordpress", "static": "repo"}.get(engine, "blog")  # чем у этого сайта должен быть доступ
    if kind == "repo" and place in ("subdomain", "none"):
        kind = "blog"  # сайт из репозитория, но клиент выбрал блог на поддомене (решение 768)
    if kind == "blog" and site is not None:
        # ответ клиента «где выходят статьи» (решение 768): без ответа поддомен не навязываем; раздел сайта на движке,
        # куда сами мы не публикуем, означает ручную публикацию клиентом (решение 94), а не «нет доступа»
        if place is None:
            return {"ready": False, "kind": "blog", "reason": "place_unknown"}
        if place == "path":
            return {"ready": False, "kind": "blog", "reason": "manual_section"}
    return {"ready": False, "kind": kind, "reason": "no_access"}


def current_target(db, client_id) -> str | None:
    """Назначение строк (`adapter.target()`) у способа, который `LiveSource.get` выбрал бы сейчас, или None: публиковать
    некуда. Без сети и ключей."""
    chosen = site_target(db, client_id)
    if chosen["kind"] == "tilda":  # server_pending только для кабинета: учетку Тильды публикатор видит сам
        site = client_rows.one(db, Site, client_id)
        if site is None or tilda_blocker(site, repo_access.state(db, client_id)) is not None:
            return None
        return "tilda:%s" % site.tilda_project_id
    if not chosen["ready"]:
        return None
    if chosen["kind"] == "wordpress":
        row = wp_credentials.get(db, client_id)
        return wordpress_target(row.site_url) if row is not None and row.site_url else None
    if chosen["kind"] == "repo":
        return repo_access.target(db, client_id)
    blog = blog_channel_for(db, client_id)
    return blog.target() if blog is not None else None
