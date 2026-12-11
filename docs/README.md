# Навигатор по документации Echo AI

Одна точка входа для новых агентов. Обновляется в том же PR, где добавлен, переименован или удален документ. План ревизии: Issue «Документы: ревизия и навигатор».

## Читать первыми (по порядку)
1. [AGENTS.md](../AGENTS.md) общие правила, роли, безопасность, проверка доставки.
2. [CLAUDE.md](../CLAUDE.md) особенности роли Claude и экономия.
3. [STATUS.md](STATUS.md) что сделано, блокеры, вопросы владельцу (источник правды по состоянию).
4. [DECISIONS.md](DECISIONS.md) принятые решения с номерами (источник правды по архитектуре и продукту; не переписывать, только дополнять). Не целиком: решения по теме задачи и последние записи (решение 61).
5. Своя задача: GitHub Issues (очередь) и Issue #181 (координация), #137 (ChatGPT).

## Карта по темам
| Тема | Документ | Тип |
|---|---|---|
| Продукт, предложение клиенту | [PRODUCT.md](PRODUCT.md) | справка |
| Этапы и условия-ворота | [ROADMAP.md](ROADMAP.md) | план |
| Архитектура, схема сервера, публикация | [ARCHITECTURE.md](ARCHITECTURE.md) | спецификация |
| Кабинет клиента (экраны, API, вход) | [CABINET.md](CABINET.md) | спецификация |
| Админка (роли, финансы, журнал) | [ADMIN.md](ADMIN.md) | спецификация |
| Запуск кабинета на сервере | [LAUNCH-CABINET.md](LAUNCH-CABINET.md) | процедура |
| Живые проверки кабинета после выката | [LIVE-CHECKS-CABINET.md](LIVE-CHECKS-CABINET.md) | чек-лист |
| Координация сессий, проверки по SHA (решение 58) | [COORDINATION.md](COORDINATION.md) | правила |
| Руководство координатора | [COORDINATOR.md](COORDINATOR.md) | процедура |
| Файлы старого окружения: что потеряно | [MISSING-FILES.md](MISSING-FILES.md) | справка |
| Аудит кабинетов (срез 11.12, разрывы с кодом) | [AUDIT-CABINETS.md](AUDIT-CABINETS.md) | срез состояния |
| Скорость проверок CI (замеры) | [CI-SPEED.md](CI-SPEED.md) | доказательства |
| Качество статей, допуск, чек-лист | [CONTENT-QUALITY.md](CONTENT-QUALITY.md) | правила |
| Контент-план echo-ai.tech | [CONTENT-PLAN-echo-ai.md](CONTENT-PLAN-echo-ai.md) | план |
| Справочник обновлений поиска на сайте: формат данных для авторов | [content/echo-ai/updates/README.md](../content/echo-ai/updates/README.md) | правила |
| Данные Вордстата (замеры 09.12) | [research/wordstat-2026-12-09](research/wordstat-2026-12-09/README.md) | доказательства |
| Яндекс: OAuth и регистрация приложения | [oauth-yandex.md](oauth-yandex.md) | справка |
| SEO-интеграции (Яндекс, Google, IndexNow) | [SEO-INTEGRATIONS.md](SEO-INTEGRATIONS.md) | справка |
| Бесплатный аудит с лендинга (открытый API) | [AUDIT-PUBLIC.md](AUDIT-PUBLIC.md) | спецификация |
| Письма (Postbox) | [EMAIL.md](EMAIL.md) | справка |
| Бот уведомлений Telegram | [TELEGRAM-NOTIFY.md](TELEGRAM-NOTIFY.md) | справка |
| Публикация в Telegram-канал клиента | [TELEGRAM.md](TELEGRAM.md) | справка |
| Публикатор Тильды | [TILDA-PUBLISHER.md](TILDA-PUBLISHER.md) | прототип |
| Сервер: состояние и доступ | [server-setup.md](server-setup.md) | справка |
| DNS через Beget | [dns-beget.md](dns-beget.md) | процедура |
| Ввод секретов на сервере | [set-secret.md](set-secret.md) | процедура |
| Практики владельца: что применено и что нет (решение 61) | [PRACTICES.md](PRACTICES.md) | справка |
| Аудит публичного репозитория (#180) | [security/PUBLIC-REPO-AUDIT-180.md](security/PUBLIC-REPO-AUDIT-180.md) | доказательства |
| Операции, скрипты сервера | [../ops/README.md](../ops/README.md) | справка |
| Фронтенд: контракт API | [../web/docs/CONTRACT.md](../web/docs/CONTRACT.md) | контракт |
| Руководства клиенту (Тильда, Метрика и др.) | [../web/src/guides/README.md](../web/src/guides/README.md) | тексты для клиента |
| Бриф echo-ai.tech (публичный) | [../content/echo-ai/brief-public.md](../content/echo-ai/brief-public.md) | факты для статей |

## Исторические материалы
- [claude-handoff.md](claude-handoff.md) начальная передача проекта 08.12.2026. Предложения из нее приняты или заменены (ARCHITECTURE.md, DECISIONS.md). Для текущей работы не использовать.

## Документы в открытых PR (после слияния добавить в карту)
| Документ | PR |
|---|---|
| INVENTORY-2026-12-11.md (инвентаризация) | #188 |

## Правила содержания
- У факта один дом: состояние в STATUS.md, решения в DECISIONS.md, остальное в тематическом документе. В других местах только ссылка.
- Номер решения не переиспользовать. Устаревшее решение помечается «заменено решением N», не удаляется.
- Временные материалы (макеты, скриншоты, выгрузки) удалять только после сверки с реализацией и переноса требований в тематический документ; в PR указать, куда перенесено.
- Без секретов и персональных данных. Без буквы «ё».
