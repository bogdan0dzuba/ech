# Кабинет Echo AI (web/)

Статическое приложение Vite + React + TypeScript для app.echo-ai.tech. Дизайн перенесен из прототипа
(`bogdan0dzuba/seo-engine`, `prototype/`, документ DESIGN.md). Контракт API: `docs/CABINET.md`, раздел 4, и `docs/ADMIN.md`.

## Правила
- Данные только через интерфейс `Api` (`src/api/types.ts`). Боевой клиент `src/api/client.ts` ходит на `https://api.echo-ai.tech` с cookie (`credentials: include`), токенов и секретов в коде нет.
- Демо-API `src/api/mock.ts` включается только сборкой `VITE_API_MODE=mock` (e2e, скриншоты). В боевой бандл он не попадает: проверяет `npm run check:bundle`.
- Нет данных = «нет данных», не ноль. Буква е с двумя точками в интерфейсе не используется (e2e это проверяет).
- Решения о правах принимает сервер. Скрытые пункты меню и разделы админки только удобство.
- Тексты инструкций подключения лежат в `src/guides/` (другая задача), экраны на них только ссылаются.
- Админка: янтарный цвет (`--admin-*`) и значок «Админ», цвет не единственный признак.

## Команды
```sh
npm ci
npm run dev           # боевой API (нужен api.echo-ai.tech или VITE_API_ORIGIN)
npm run dev:mock      # демо-API, http://127.0.0.1:5174
npm run typecheck
npm test              # vitest
npm run build && npm run check:bundle
npm run build:mock && node e2e/serve.mjs &    # как в CI: сборка с действующей политикой страниц (docs/PAGE-POLICY.md); затем:
BASE=http://127.0.0.1:5174 node e2e/run.mjs --shots   # desktop 1360×900 и iPhone 13, нужен Playwright
```

Экран «Что мы нашли» (шаг «Сайт» мастера подключения) в демо: адреса `beget.example`, `cloudflare.example`, `timeweb.example`, `selectel.example` (старые серверы), `dnsunknown.example` (провайдер не определен), `dnsnodata.example` (не удалось проверить), `client.tilda.ws` (адрес платформы). Остальные демо-адреса отвечают пробой без полей домена и блога («не проверялось»).

Демо-сценарии выбираются параметром `?mock=`: `fresh` (по умолчанию), `connected`, `failing`, `empty`, `admin`;
`?mock_login=1` входит, `?mock_login=0` выходит.

## Выкат
Caddy для app.echo-ai.tech отдает `/opt/echo/current/web` (см. `ops/Caddyfile`). `deploy.yml` собирает
`web/` (тесты, `npm run build`, `check:bundle`) и кладет `web/dist` в релиз как `web/` рядом с `site/`. После слияния в main
изменения `web/` (кроме тестов) выкатываются сами (решение 739): `deploy.yml` ждет зеленых проверок коммита, затем
`scripts/deploy_auto_gate.py` решает, можно ли без человека. Миграции не только с добавляющими операциями (решение 1250), зависимости, `ops/`, стоп-кран
и состояние после отката дают красный запуск «Нужен ручной выкат»: тогда координатор выкатывает `main` вручную (workflow_dispatch).
