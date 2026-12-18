/// <reference types="vite/client" />
interface ImportMetaEnv {
  /** "mock" включает демо-API (только для e2e и скриншотов). Иначе боевой API. */
  readonly VITE_API_MODE?: string;
  /** Адрес API, по умолчанию https://api.echo-ai.tech. Пустая строка = тот же origin (для разработки с прокси). */
  readonly VITE_API_ORIGIN?: string;
  /** Коммит сборки (deploy.yml); сравнивается с /version.txt релиза, решение 938. Пусто: проверка версии выключена. */
  readonly VITE_APP_VERSION?: string;
}
