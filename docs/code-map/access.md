# Вход и доступ

Назначение: Вход (Яндекс ID, почта, пароль, TOTP), сеансы, роли, приглашения по ссылке, режим поддержки, команда админов.
Сервер: `access` `access_github*` `access_invites` `access_page` `access_providers` `access_routes` `access_site` `access_social*` `access_telegram` `account_*` `auth_*` `email_*` `mail` `mail_check` `mail_templates` `mail_unsubscribe` `mfa*` `totp*` `passwords` `support*` `team_routes` `work_access` `admin_routes` `admin_invite_mail` `admin_audit_routes`
Кабинет: `auth/` `screens/Login*` `screens/AccessInvite*` `screens/Account*` `screens/Sessions*` `screens/Email*` `screens/Support*` `accessLink*` `accessGithub*` `connectGuide*` `roles*` `admin/Team.*` `admin/TeamRights*` `admin/Audit*` `admin/Totp*` `admin/totp*` `admin/team*` `admin/Admin*` `admin/reauthText*`
Документы: `CABINET.md` `ADMIN.md` `ACCOUNT-SWITCH.md` `EMAIL.md` `oauth-yandex.md`
Тесты: `test_access_*` `test_connect_guide` `test_account_*` `test_login` `test_logout_all` `test_email_login` `test_mail` `test_mail_unsubscribe` `test_password_*` `test_admin_totp*` `test_admin_team` `test_admin_audit` `test_support_*` `test_owner_from_code` `test_work_*`

Входы: маршруты `/auth/*`, `/api/account/*`, `/api/admin/*`, страница по ссылке `/access-link`.

Не ломать:
- Каждый маршрут админки проходит `require_admin`, роль читается из базы.
- Токен сеанса в базе только в виде sha256.
- Режим поддержки только на чтение.
- Приемка всегда полного уровня (`REVIEW-TIERS.md`, раздел 2).
