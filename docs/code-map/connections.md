# Подключения

Назначение: Доступы клиента к Яндексу, Google, WordPress, репозиторию сайта, Telegram, ВКонтакте и Тильде.
Сервер: `connections` `yandex_oauth` `yandex_api` `google_oauth` `google_api` `google_routes` `github_app*` `github_oidc` `gh_guard` `repo_*` `admin_repo_routes` `admin_tilda_routes` `tg_*` `vk_*` `threads_*` `dzen_*` `webmaster` `webmaster_routes` `resource_match` `token_health` `wp_*` `shown_version` `attempts`
Кабинет: `screens/Connect*` `screens/connections-screen*` `screens/Github*` `screens/GoogleAccess*` `screens/GoogleSetup*` `screens/ProviderGuide*` `screens/ReconnectBanner*` `screens/RepoAccess*` `screens/ResourceParts*` `screens/TelegramAccess*` `screens/VkAccess*` `screens/ThreadsAccess*` `threadsChannel*` `screens/Dzen*` `screens/dzen*` `screens/WebmasterVerify*` `screens/WordPressAccess*` `screens/WordPressSection*` `screens/SetupSteps*` `screens/DnsRecordCard*` `screens/CopyForAi*` `screens/Guide*` `screens/Handoff*` `connectReturn*` `connections*` `expectedSite*` `discoverCache*` `dnsGuide*` `google*` `providers*` `resources*` `repoAccess*` `tgChannel*` `vkChannel*` `wizard*` `setup.*` `guides*` `guides/` `admin/RepoFormat*` `admin/repoFormat*`
Документы: `CABINET.md` `oauth-google.md` `oauth-yandex.md` `GITHUB-APP.md` `SITE-REPO.md` `TELEGRAM.md` `VK.md` `THREADS.md` `SEO-INTEGRATIONS.md` `CONNECT-AUTO.md` `CONNECT-HANDOFF.md`
Тесты: `test_attempts` `test_connections` `test_google` `test_google_scopes` `test_google_whitelist` `test_github_app` `test_gh_guard` `test_repo_*` `test_tg_channel` `test_vk_access` `test_threads_access` `test_dzen*` `test_webmaster` `test_webmaster_rights` `test_resource_match` `test_token_health` `test_wp_*` `test_yandex_oauth`

Входы: `/api/connections/*` (маршруты Яндекса лежат в `api_routes`, область «Ядро»), `/api/repo-access/*`, `/api/site/webmaster/*`, суточная служба `python -m echo_api.token_health`.

Не ломать:
- Токены и пароли хранятся только зашифрованными и не попадают в ответы и журналы.
- В кабинете доступ меняет владелец клиента, режим поддержки только читает. Без входа доступ дают по ссылке сотрудника (`access_*`, область «Вход»); часть настроек задает админка.
- Внешние вызовы и подключения всегда полного уровня приемки.
