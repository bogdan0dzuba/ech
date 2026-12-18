# Главная: результаты работы Echo AI (Issue 865, пакет П3, решение 880)

Главная отвечает владельцу бизнеса за 10 секунд на четыре вопроса. «Аналитика» остается местом подробного изучения чисел (решение 134): Главная не повторяет ее графики и таблицы.

| Вопрос | Блок Главной | Откуда (`GET /api/home/results`) |
|---|---|---|
| Что Echo AI сделал за мои деньги? | плитки «Опубликовано статей», «В поиске», «Улучшено страниц», список «Выполнено» | `work.published`, `work.in_search`, `work.improved`, `done[]` |
| Какой результат это принесло? | «Переходы из поиска через наши статьи», «Заявки через статьи», сравнение «статьи Echo AI / остальной сайт» | `results.articles` (решение 864), `results.yandex` (решение 154) |
| Улучшаются ли показатели? | динамика статей по месяцам, изменение сайта к прошлому периоду и к исходной точке (плитки «Аналитики» не повторяются: одна строка и ссылка) | `history[]`; сайт целиком: `/api/site/health/periods` |
| Что Echo AI будет делать дальше? | «Дальше»: сколько статей осталось выпустить в месяце, очередь статей, «Нужно от вас» или «Echo AI продолжает работу сам» | `planned`, шаги запуска (экран), статьи на согласовании (`/api/articles`) |

## Правила чисел

- Нет данных = `null` с причиной (`reason`), не ноль. 0 только как факт базы (статей за период не вышло).
- Окно работ: последние 28 или 90 дней по сегодня или с даты начала работы; окно чисел сервисов кончается на 3 дня раньше. Экран подписывает даты окна у чисел.
- Вклад Echo AI считается только по адресам наших статей; сайт показывается отдельно и рядом, весь рост сайта Echo AI не приписывается.
- Методики не смешиваются: визиты из поиска (Метрика, все поисковые системы), клики Google (Search Console), клики Яндекса по адресам (Вебмастер) это разные плитки.
- «В поиске»: Яндекс по состоянию страницы, Google по факту показов в первые 28 дней; непроверенное не считается «не в поиске».
- Режим поддержки: числа Google скрыты (решение 110).

## Ответ

`period`, `from`, `to` (окно работ), `reason` (`start_unknown`, `too_early` у «с начала»), `started_on`, `today`;
`work.published` (`period`, `site`, `total`); `work.in_search.yandex` (`status`, `reason`, `in_search`, `checked`, `total`, `checked_at`), `work.in_search.google` (`status`, `reason`, `shown`, `checked`, `total`); `work.improved` (`status`, `reason`: `not_enabled`, `not_available`, `site_missing`; `period`, `total`);
`results.articles` (ответ `GET /api/site/articles-contribution` того же периода), `results.yandex` (`status` ok, partial, no_data; `reason`; `impressions`, `clicks`, `days`, `days_total`, `from`, `to`);
`history[]` (`month`, `published`, `cumulative`, `before`); `done[]` (`kind`: published, improved, plan_approved; `day`, `title`, `url`, `channels`, `field`, `version`), `done_total`;
`planned` (`month`: `from`, `to`, `due`, `published`, `remaining` или null; `package`; `queue[]`: `title`, `state` scheduled, awaiting_merge, in_progress, `after`; `queue_total`, `revising`, `edits_waiting`); `google_hidden`.
