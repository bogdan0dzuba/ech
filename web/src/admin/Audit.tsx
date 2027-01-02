import { useCallback, useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { AuditEntry, AuditValue } from "../api/types";
import { Banner, EmptyState, ErrorState, LoadingBlock, PageHead } from "../ui/kit";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import { aiKeyErrorText, fmtDateTime, isAdminOnly, isSectionClosed } from "./aiKeysModel";

/** Понятные названия действий. Незнакомое действие показываем как есть: журнал не прячет записи. */
export const ACTION_LABEL: Record<string, string> = {
  "client.prepare": "Создана карточка для оплаты",
  "client.invite_link": "Приглашение связано с карточкой клиента",
  "client.login_opened": "Клиенту открыт вход в кабинет",
  "client.login_closed": "Клиенту закрыт вход в кабинет",
  "client.test": "Изменена метка «Тест» у проекта",
  "client.archive": "Проект убран в архив или возвращен",
  "client.hidden": "Проект скрыт от администраторов или показан",
  "client.claimed": "Клиент получил доступ к оплаченной карточке",
  "admin.grant": "Выданы права админа",
  "admin.revoke": "Сняты права админа",
  "admin.sections": "Изменены доступы админа",
  "admin.invite": "Приглашение админа",
  "admin.invite_cancel": "Приглашение отменено",
  "admin.invite_used": "Приглашение использовано",
  "team_project.assign": "Изменен общий сайт команды",
  "admin.totp_enroll": "Подключено приложение для кодов",
  "admin.totp_reset": "Сброшено приложение для кодов админа",
  "admin.totp_recovery_regenerate": "Выпущены новые коды восстановления",
  "admin.mfa_recovery_used": "Вход по коду восстановления",
  "admin.mfa_locked": "Ввод кода заблокирован после неверных попыток",
  "admin.mfa_blocked": "Ввод кода закрыт до сброса после 20 неверных попыток",
  "role.grant_super_admin": "Выдана роль суперадмина",
  "signup.mode": "Изменен режим регистрации",
  "signup.allow_add": "Добавлен в список допуска",
  "signup.allow_remove": "Убран из списка допуска",
  "ai_key.create": "Добавлен ключ ИИ",
  "ai_key.update": "Изменен ключ ИИ",
  "ai_key.delete": "Удален ключ ИИ",
  "ai_key.primary": "Сменен основной ключ ИИ",
  "ai_key.check": "Проверка ключа ИИ",
  "notify_bot.set": "Сохранен токен Telegram-бота",
  "notify_bot.webhook": "Webhook Telegram-бота",
  "vk_key.set": "Сохранен ключ ВКонтакте",
  "vk_key.remove": "Удален ключ ВКонтакте",
  "notify_bot.remove": "Удален Telegram-бот",
  "site_audit.create": "Запущен аудит сайта для продажи",
  "site_audit.pdf": "Скачан PDF аудита для продажи",
  "staff_chat.code": "Выдан код для диагностики через бота",
  "staff_chat.linked": "Подключена диагностика через бота",
  "staff_chat.unlinked": "Диагностика через бота отключена",
  "audit_lead.reveal": "Показан контакт заявки аудита",
  "audit_lead.status": "Изменен статус заявки аудита",
  "audit_lead.erase": "Удалена заявка аудита",
  "audit_lead.erase_by_contact": "Удалены заявки аудита по контакту (отзыв согласия)",
  "audit_lead.expire": "Заявки аудита удалены по сроку хранения",
  "audit_mail.confirm": "Человек подтвердил письма с советами и предложениями",
  "audit_mail.stop": "Человек отписался от советов и предложений",
  "audit_mail.stop_by_staff": "Почта отписана от советов и предложений по просьбе человека",
  "audit_consent.set": "Включен сбор контактов аудита",
  "audit_consent.off": "Выключен сбор контактов аудита",
  "ai_probe.work_unavailable": "Замер прерван из-за остановки работ",
  "domain_move.prepare": "Подготовлена карточка для нового домена",
  "domain_move.activate": "Выдан доступ к новому домену",
  "domain_move.cancel": "Подготовка нового домена отменена",
  "project.handoff": "Проект передан другому сотруднику",
  "client.add": "Добавлен клиент",
  "client.stall_seen": "Замечен застой в ходе работы клиента",
  "client.stall_cleared": "Застой клиента снят",
  "client.stall_alert": "Команде отправлено оповещение о застое",
  "client.stall_alert_failed": "Оповещение о застое не отправлено",
  "client.stall_scan": "Последняя проверка застоев",
  "client.stall_note": "Сменилась причина застоя",
  "client.google_check": "Отмечена проверка санкций Google",
  "client.google_check_asked": "Команду попросили проверить санкции Google",
  "client.google_check_failed": "Просьба проверить санкции Google не отправлена",
  "client.queue_digest": "Команде отправлена сводка очереди",
  "client.queue_digest_failed": "Сводка очереди не отправлена",
  "team_alert.code": "Выдан код для чата оповещений",
  "team_alert.linked": "Подключен чат оповещений",
  "team_alert.unlink": "Чат оповещений отключен",
  "team_alert.blocked": "Бот удален из чата оповещений",
  "bank_feed.token": "Сохранен токен банка",
  "bank_feed.accounts": "Изменен выбор счетов банка",
  "finance.account_hide": "Счет банка убран из «Финансов»",
  "finance.account_show": "Счет банка возвращен в «Финансы»",
  "bank_feed.show_payer": "Изменен показ плательщика в приходах",
  "bank_feed.code": "Выдан код для чата приходов",
  "bank_feed.linked": "Подключен чат приходов",
  "bank_feed.unlinked": "Чат приходов отключен",
  "admin.disable": "Админу отключен вход",
  "ai_panel.aliases": "Изменены названия бренда для нейросетей",
  "ai_panel.approve": "Утвержден набор вопросов нейросетям",
  "ai_panel.discard": "Удален черновик вопросов нейросетям",
  "ai_panel.draft": "Создан черновик вопросов нейросетям",
  "ai_panel.question": "Изменен вопрос нейросетям",
  "audit_proposal.approve": "Утверждено коммерческое предложение",
  "audit_proposal.create": "Создано коммерческое предложение",
  "brief.approve": "Утвержден бриф",
  "brief.copy_deleted": "Отмечено удаление копии брифа",
  "brief.export": "Выгружен бриф",
  "client.invite_used": "Клиент вошел по приглашению",
  "content_input.export": "Выгружены материалы для статей",
  "content_input.folder_taken": "Материалы для статей не выгружены: папка с именем клиента занята, переименуйте клиента или освободите папку",
  "cost.link": "Расход привязан к операции",
  "cost.create": "Добавлен расход",
  "cost.void": "Расход отменен",
  "deletion.reopen": "Заявка на удаление открыта снова",
  "finance.bank_sync": "Обновлены операции банка",
  "index_gate.settings": "Изменена проверка индексации перед выпуском статей",
  "organization.create": "Создана организация",
  "organization.link": "Сайт привязан к организации",
  "organization.rename": "Организация переименована",
  "organization.unlink": "Сайт отвязан от организации",
  "package.assign": "Назначен тариф",
  "package.end": "Тариф завершен",
  "package.extend": "Тариф продлен",
  "package.start": "Тариф начат",
  "payment.create": "Добавлена оплата",
  "payment.link": "Оплата привязана к операции",
  "payment.void": "Оплата отменена",
  "publication.decision": "Принято решение по публикации",
  "publication.retry": "Повторена публикация",
  "publication.prices_checked": "Проверены цены на странице вышедшей статьи",
  "publication.undo_published": "Отменена отметка «вышло»",
  "publication.revisions_export": "Выгружены правки статей",
  "receipt.assign": "Поступление привязано к клиенту",
  "receipt.undo": "Отменена привязка поступления",
  "repo.format": "Изменен формат статей репозитория",
  "repo.format_suggest": "Предложен формат статей репозитория",
  "repo.format_alert": "Команде отправлено: формат статей ждет решения",
  "repo.format_alert_done": "Формат статей больше не ждет решения",
  "repo_blob.decision": "Принято решение по файлу репозитория",
  "sales.credit": "Изменен учет продажи",
  "strategy.generation_export": "Выгружен план для написания статей",
  "strategy.month": "Изменено число статей в месяц",
  "strategy.topic_review": "Тема проверена",
  "strategy.topic_unreview": "Снята проверка темы",
  "strategy.topic_ymyl": "Изменена отметка чувствительной темы",
  "strategy.topics_import": "Загружены темы",
  "strategy.topics_input_export": "Выгружены данные для тем",
  "tariff.create": "Добавлен тариф",
  "tariff.update": "Изменен тариф",
  "tilda.connect": "Подключена Tilda",
  "tilda.disconnect": "Tilda отключена",
  "admin.enable": "Админу включен вход",
  "account.password_changed": "Изменен пароль",
  "account.password_set": "Задан пароль",
  "account.password_removed": "Пароль удален",
  "account.yandex_linked": "Добавлен вход через Яндекс",
  "account.email_linked": "Добавлен вход по e-mail",
  "account.yandex_unlinked": "Отвязан вход через Яндекс",
  "account.email_unlinked": "Отвязан вход по e-mail",
  "account.session_ended": "Закрыта сессия",
  "support.request": "Открыта страница кабинета клиента",
  "weekly_report.rebuild": "Недельный отчет собран заново",
  "strategy.topics_delivery": "Доставка тем стратегии",
  "account.switch": "Переход в другой аккаунт",
  "support.start": "Открыт кабинет клиента",
  "support.end": "Закрыт кабинет клиента",
  "deletion.executed": "Данные клиента удалены",
  "publisher_hold": "Публикация остановлена",
  "publisher_release": "Публикация снова разрешена",
  "ai_probe.limit": "Изменен лимит расходов на вопросы нейросетям",
  "ai_probe.live": "Переключены платные вопросы нейросетям",
  "ai_launch.run": "Команда запуска платных функций из GitHub Actions",
  "client.contacts": "Изменены контакты клиента",
  "client.pause": "Клиент поставлен на паузу",
  "client.resume": "Пауза клиента снята",
  "client.slug": "Изменен короткий адрес клиента",
  "client.status": "Изменен статус клиента",
  "client.internal": "Изменена метка «Наш сайт»",
  "client.invite": "Выдано приглашение клиенту",
  "client.invite_resend": "Приглашение клиенту отправлено повторно",
  "client.invite_cancel": "Приглашение клиенту отменено",
  "client.invite_expired": "Удалены приглашения, по которым не вошли",
  "admin.totp_disable": "Отключено приложение для кодов",
  "audit_lead.add": "Заявка внесена вручную",
  "audit_lead.note": "Изменены заметки по заявке",
  "audit_lead.recheck": "Повторно проверен сайт заявки",
  "audit_lead.sales": "Изменены переговоры по заявке",
  "audit_lead.pdf": "Скачан полный отчет по заявке",
  "finance.account_create": "Добавлен счет",
  "finance.account_update": "Изменен счет",
  "finance.account_remove": "Убран счет без номера и операций",
  "finance.account_reopen": "Счет снова открыт: банк прислал операцию позже дня закрытия",
  "finance.category_create": "Добавлена статья учета",
  "finance.category_update": "Изменена статья учета",
  "finance.category_seed": "Добавлены начальные статьи учета",
  "finance.import_upload": "Загружена выписка",
  "finance.import_confirm": "Выписка подтверждена",
  "finance.import_reject": "Загрузка выписки отменена",
  "finance.export": "Выгружены операции",
  "finance.label": "Размечены операции",
  "bank_feed.remove": "Приходы на счет отключены, токен банка стерт",
  "bank_feed.topic": "Изменена тема чата приходов",
  "team_alert.topic": "Изменена тема чата оповещений",
  "admin.invite_mail_result": "Результат письма с приглашением админу",
  "client.invite_mail": "Отправка письма с приглашением клиенту",
  "client.invite_mail_result": "Результат письма с приглашением клиенту",
  "client.slug_released": "Короткий адрес удаленного клиента закреплен, другому не выдается",
  "content_input.phrases": "Обновлены поисковые фразы клиента для автора",
  "content_input.queries": "Переданные автору запросы из Вебмастера отозваны",
  "content_input.plan_seen": "План статей передан автору",
  "content_input.plan_missing": "Отметка о передаче плана статей снята",
  "service.activation": "Изменена автопубликация по тарифу",
  "draft_picture.switch": "Переключены картинки к черновикам у всех клиентов",
  "draft_rewrite.switch": "Переключена переделка черновиков у всех клиентов",
  "threads_app.set": "Сохранено приложение Threads",
  "threads_app.remove": "Удалено приложение Threads",
  "deletion.approved": "Заявка на удаление одобрена",
  "deletion.declined": "Заявка на удаление отклонена",
  "baseline.create": "Заведен исходный срез клиента",
  "baseline.control": "Изменена контрольная страница исходного среза",
  "baseline.item": "Добавлено значение в исходный срез",
  "baseline.capture": "В исходный срез перенесены числа из «Здоровья сайта»",
  "baseline.seal": "Исходный срез запечатан",
};

const GROUPS = [
  { id: "", label: "Все действия" },
  { id: "admin", label: "Админы и доступы" },
  { id: "signup", label: "Регистрация" },
  { id: "ai_key", label: "Ключи ИИ" },
  { id: "notify_bot", label: "Telegram-бот" },
  { id: "team_alert", label: "Чат оповещений команды" },
  { id: "bank_feed", label: "Приходы на счет" },
  { id: "site_audit", label: "Аудит для продаж" },
  { id: "audit_lead", label: "Заявки аудита" },
  { id: "audit_consent", label: "Согласие на сбор контактов" },
  { id: "audit_mail", label: "Письма по заявкам" },
  { id: "ai_probe", label: "Замеры нейросетей" },
  { id: "team_project", label: "Общий сайт команды" },
  { id: "domain_move", label: "Переходы на другой домен" },
  { id: "project", label: "Передача проектов сотрудникам" },
  { id: "role", label: "Роли" },
];

const ROLE_LABEL: Record<string, string> = { super_admin: "суперадмин", admin: "админ", system: "система" };

const showValue = (v: AuditValue): string => (v === null ? "нет данных" : v === true ? "да" : v === false ? "нет" : String(v));

/** Подписи и значения в «Подробностях». Незнакомое показываем как есть. */
const DETAIL_LABEL: Record<string, string> = {
  before: "было", after: "стало", old: "было", new: "стало", sections: "разделы", added: "открыто", removed: "закрыто", fields: "поля",
  result: "итог", reason: "причина", source: "откуда", status: "состояние", error: "ошибка", method: "способ", failures: "неверных попыток", minutes: "минут",
  sessions_ended: "закрыто сессий", merged: "аккаунты объединены", login_restored: "вход включен снова", totp_removed: "приложение снято", replaced: "замена прежнего", recovery_left: "осталось кодов",
  mail_status: "письмо", mail_attempted: "отправляли письмо", accounts: "счетов", picked: "выбрано", shown: "в отчетах", notify: "пишем в Telegram", on: "включено", test: "тестовый", internal: "наш сайт",
  entered_before: "была внесена вручную", other_project_confirmed: "похожая оплата другого сайта подтверждена", transaction_id: "номер операции",
  rows: "строк", rows_new: "новых строк", rows_removed: "удалено строк", errors: "ошибок", count: "количество", company: "компания", site: "сайт", plan: "тариф",
  active: "действует", brands: "названий бренда", cleared: "значение убрано", competitors: "конкурентов", contact: "контакт", created: "создан", domains: "доменов", done: "выполнено", ends_on: "действует до", how: "как", ids: "номера операций", incomplete: "просмотрено не все", invite: "приглашение", invite_id: "номер приглашения", kept_projects: "оставлены проекты", key: "ключ вопроса", lead_id: "номер заявки", marked: "отмечено", merge_sha: "версия слияния", min_pages: "нужно страниц", missing: "не хватает", note: "есть заметка", note_id: "номер заметки", op: "что сделано", owner_id: "номер владельца", package_kind: "вид тарифа", payments: "перенесено оплат", preparation: "номер подготовки", previous: "было раньше", price_changed: "цена изменена", receipt: "с поступлением", received_on: "получен", recipient: "кому", referred_by: "кто привел", report_id: "номер заявки", request_id: "номер заявки на удаление", rows_duplicate: "повторных строк", run: "кто запустил", sale: "с продажей", scanned: "просмотрено", schema: "версия формата", skipped: "пропущено", slug: "короткий адрес", start: "начало", started_on: "действует с", support_session_id: "номер просмотра кабинета", term_months: "срок, месяцев", transfer_ack: "передача за границу подтверждена", unreadable: "не прочитано", value: "значение", warnings: "замечания", week: "неделя с", withheld: "не выгружено", without_ext: "без расширения", working_days: "рабочих дней", overdue: "срок пропущен", ymyl: "чувствительная тема", articles: "статей", payment: "оплата", via: "через", had: "было подключено", seen: "просмотрено", carried: "перенесено", linked: "привязана операция", mismatch: "суммы расходятся", overlap: "сроки пересекаются", hidden: "скрыт", archived: "в архиве", password_removed: "пароль удален", plan_sha: "отпечаток плана", price: "цена",
  key_changed: "ключ заменен", topic: "в теме группы", chat_type: "вид чата", other_company: "счет другой компании", kop: "цена, коп.", name: "название", model: "модель", host: "адрес",
  field: "что меняли", basis: "основание", post_id: "номер страницы", auto: "без человека", by_client: "сделал клиент", client_approves: "клиент согласует статьи", kind: "вид", pr: "запрос на изменение", limit: "предел в сутки", listed: "в списке", sha: "отпечаток", is_primary: "основной", was_primary: "был основным", bot: "бот", ok: "успешно", version: "версия", package: "номер тарифа", outcome: "решение", decision: "решение", min_share: "нужная доля в поиске",
  client: "номер клиента", client_id: "номер клиента", user_id: "номер человека", seat: "готовый кабинет", topics: "тем", files: "файлы", articles_per_month: "статей в месяц", system: "нейросеть", direction: "куда изменен", route: "страница", enabled: "включено", webhook_deleted: "связь с Telegram снята",
};
const SECTION_VALUE: Record<string, string> = {
  clients: "клиенты", articles: "статьи", ai_keys: "ключи ИИ", service_packages: "тарифы и автопубликация", tariffs: "создание тарифов", finance: "ДДС и финансы", finance_view: "прибыль и счет Echo AI", receipts: "поступления", api: "API и интеграции",
  audit: "журнал действий", leads: "заявки аудита", settings: "настройки платформы", team: "команда",
};
const LEAD_VALUE: Record<string, string> = { new: "новая", in_work: "в работе", done: "обработана" };
const DETAIL_VALUE: Record<string, Record<string, string>> = {
  "admin.grant": SECTION_VALUE, "admin.sections": SECTION_VALUE, "admin.invite_used": SECTION_VALUE,
  "client.status": { trial: "пробный", suspended: "приостановлен", closed: "закрыт", deleted: "удален", active: "работает" },
  "signup.mode": { closed: "закрыта", allowlist: "по списку", open: "открыта всем", interface: "выбран в кабинете", server: "настройки сервера" },
  "client.google_check": { clean: "пусто", found: "есть запись" },
  "audit_lead.status": LEAD_VALUE, "audit_mail.stop": { letter: "ссылка в письме" },
  "admin.invite_cancel": { role_changed: "сменилась роль пригласившего" },
};

const MAIL_VALUE: Record<string, string> = {
  accepted: "принято почтой к отправке", rejected: "почта отказала", unknown: "неизвестно, ушло ли", disabled: "отправка писем выключена",
  inactive: "приглашение уже не действует", rate_limited: "слишком часто, не отправляли", no_email: "нет адреса почты",
};
const METHOD_VALUE: Record<string, string> = { totp: "приложение для кодов", recovery: "код восстановления" };
/** Значения, понятные по названию поля, у какого бы действия оно ни было. */
const KEY_VALUE: Record<string, Record<string, string>> = {
  mail_status: MAIL_VALUE,
  field: { title: "заголовок", excerpt: "краткое описание", link: "ссылка в тексте", text: "текст страницы" },
  basis: { manual: "вручную", title_missing: "не было заголовка", title_length: "длина заголовка", title_duplicate: "повтор заголовка", description_missing: "не было описания", description_length: "длина описания" },
  method: METHOD_VALUE,
  chat_type: { private: "личный", group: "группа", supergroup: "группа", channel: "канал" },
  fields: { name: "название", model: "модель", base_url: "адрес", key: "ключ", is_primary: "основной" },
  reason: { login_closed: "клиенту закрыт вход", previous_deleted: "прежний основной удален", staff: "отклонил сотрудник", client: "отклонил клиент", withdrawn: "зачет снят", confirmed: "подтверждено", correction: "исправление", same_day: "заявка в день оплаты", revocation: "отзыв согласия", other: "другая причина", owner_login: "вход владельца" },
  kind: { paid: "платный", free: "бесплатный", trial: "пробный", telegram: "Telegram", phone: "телефон", email: "почта" },
  how: { deleted: "отчет удален целиком", wiped: "стерта только заявка" },
  direction: { up: "увеличен", down: "уменьшен" },
  op: { add: "добавлен", edit: "изменен", remove: "убран" },
  source: { auto: "сам сервис", interface: "выбран в кабинете", server: "настройки сервера" },
  recipient: { "ech-content": "репозиторий статей" },
};

/** Действия с множеством шагов: раздел словами и шаг словами. */
const ACTION_GROUP: Record<string, string> = {
  page_edit: "Правка страницы", site_edit: "Безопасная правка", page_merge: "Объединение страниц", deletion: "Заявка на удаление", support: "Просмотр кабинета клиента",
};
const STEP_LABEL: Record<string, string> = {
  proposed: "предложена", approved: "одобрена", rejected: "отклонена", rollback: "запрошен возврат прежнего", resumed: "очередь продолжена",
  limit: "достигнут суточный предел", rollback_start: "начат возврат прежнего", check_start: "начата проверка",
};
const DELETION_ALERT: Record<string, string> = {
  submitted: "новая заявка", no_decision: "нет решения 14 дней", overdue: "срок прошел", deadline_near: "срок близко",
};
export function actionText(action: string): string {
  if (Object.prototype.hasOwnProperty.call(ACTION_LABEL, action)) return ACTION_LABEL[action];
  const [group, step, kind] = action.split(".");
  if (group === "deletion" && (step === "alert" || step === "alert_failed") && kind)
    return `Оповещение по заявке на удаление ${step === "alert" ? "отправлено" : "не отправлено"}: ${DELETION_ALERT[kind] ?? kind}`;
  return step && Object.prototype.hasOwnProperty.call(ACTION_GROUP, group) ? `${ACTION_GROUP[group]}: ${STEP_LABEL[step] ?? step}` : action;
}

export function detailText(d: AuditEntry["detail"], action = ""): string {
  if (action === "ai_probe.work_unavailable") return "Нет допуска к работе. Система — " + (d.system ?? "нет данных");
  const reasons: Record<string, string> = {
    relocation: "Сайт переехал", correction: "Исправление домена", new_site: "Новый сайт",
    client_request: "По просьбе клиента", duplicate: "Дубликат", error: "Ошибка подготовки", other: "Другая причина",
  };
  const labels: Record<string, string> = { cancel_reason: "Причина отмены" };
  if (action.startsWith("domain_move.")) labels.reason = "Причина перехода";
  const known = DETAIL_VALUE[action] ?? {};
  const own = (map: Record<string, string> | undefined, v: AuditValue) => typeof v === "string" && map && Object.prototype.hasOwnProperty.call(map, v) ? map[v] : null;
  const safe = (v: AuditValue, k = "") => action === "client.status" && v === null ? "статус не задан" : own(known, v) ?? own(KEY_VALUE[k], v) ?? (typeof v === "string" && /^[a-f0-9]{32,}$/i.test(v) ? "" : showValue(v));
  const parts = Object.entries(d)
    .filter(([k]) => !/(^|_)(hash|digest|stamp|sha1|sha256|sha512)(_|$)/i.test(k))
    .map(([k, v]) => {
      const value = typeof v === "string" && Object.prototype.hasOwnProperty.call(labels, k) ? reasons[v] ?? safe(v, k)
        : Array.isArray(v) ? v.map((x) => safe(x, k)).filter(Boolean).join(", ") || "пусто" : safe(v, k);
      return value ? `${labels[k] ?? DETAIL_LABEL[k] ?? k}: ${value}` : "";
    }).filter(Boolean);
  return parts.length ? parts.join("; ") : "нет данных";
}

export default function Audit() {
  const api = useApi();
  const [group, setGroup] = useState("");
  const [items, setItems] = useState<AuditEntry[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [error, setError] = useState<unknown>(null);
  const [more, setMore] = useState(false);

  const load = useCallback(
    async (before?: string) => {
      if (before) setMore(true);
      else setState("loading");
      try {
        const page = await api.listAudit({ action: group || undefined, before });
        setItems((old) => (before ? [...old, ...page.items] : page.items));
        setNext(page.next_before);
        setState("ready");
        setError(null);
      } catch (e) {
        setError(e);
        if (!before) setState("error");
        else setState("ready");
      } finally {
        setMore(false);
      }
    },
    [api, group],
  );
  useEffect(() => {
    void load();
  }, [load]);

  if (state === "error") {
    if (isAdminOnly(error)) return <AdminOnlyNotice />;
    if (isSectionClosed(error)) return <SectionClosedNotice />;
  }
  return (
    <div className="stack-lg">
      <PageHead title="Журнал действий" />
      <div className="field" style={{ maxWidth: 280 }}>
        <label htmlFor="audit-group">Показать</label>
        <select id="audit-group" className="input" value={group} onChange={(e) => setGroup(e.target.value)}>
          {GROUPS.map((g) => (
            <option key={g.id} value={g.id}>
              {g.label}
            </option>
          ))}
        </select>
      </div>
      {state === "loading" && <LoadingBlock rows={4} label="Загружаем журнал" />}
      {state === "error" && <ErrorState title="Не удалось загрузить журнал" hint={aiKeyErrorText(error)} onRetry={() => void load()} />}
      {state === "ready" && items.length === 0 && <EmptyState title="Нет данных">Записей по этому условию пока нет.</EmptyState>}
      {state === "ready" && items.length > 0 && (
        <div className="table-wrap cards-sm">
          <table className="t t-cards">
            <thead>
              <tr>
                <th>Когда</th>
                <th>Кто</th>
                <th>Что</th>
                <th>Подробности</th>
              </tr>
            </thead>
            <tbody>
              {items.map((e) => (
                <tr key={e.id}>
                  <td className="nowrap" data-label="Когда">{fmtDateTime(e.at)}</td>
                  <td data-label="Кто">
                    {e.actor_name ?? "нет данных"} <span className="faint small">({ROLE_LABEL[e.actor_role] ?? e.actor_role})</span>
                  </td>
                  <td data-label="Что">
                    {actionText(e.action)}
                  </td>
                  <td className="small" data-label="Подробности">{detailText(e.detail, e.action)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {error !== null && state === "ready" && <Banner kind="crit">{aiKeyErrorText(error)}</Banner>}
      {state === "ready" && next && (
        <div>
          <button className="btn" disabled={more} onClick={() => void load(next)}>
            {more ? "Загружаем…" : "Показать более старые"}
          </button>
        </div>
      )}
    </div>
  );
}
