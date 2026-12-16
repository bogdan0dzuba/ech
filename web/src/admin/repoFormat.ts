import { ApiRequestError } from "../api/types";
import { aiKeyErrorText } from "./aiKeys";

/** Тексты экрана «Формат статьи» (канал «репозиторий сайта», этап 4а, Issue #754; docs/SITE-REPO.md, раздел 3). */

export const STATUS_TEXT: Record<string, string> = {
  none: "Клиент не сохранил доступ к репозиторию сайта: предлагать формат нечем",
  no_format: "Доступ есть, формат не подтвержден: статьи клиента не уходят на сайт",
  active: "Формат подтвержден: публикатор открывает запросы на слияние со статьями",
  needs_action: "Доступ сломан (токен, права или репозиторий): клиент сохраняет доступ заново",
};

export const WARNING_TEXT: Record<string, string> = {
  not_astro: "В package.json нет Astro: на этом этапе поддерживается только Astro, формат не предлагается",
  no_collection: "Не нашли каталог статей (src/content/<имя> или base загрузчика glob)",
  mdx_majority: "Статьи в .mdx: такой формат пока не поддерживается (тело компилируется как JSX)",
  mdx_present: "В каталоге есть и .mdx: наши статьи будут .md, соседние имена мы не занимаем",
  no_frontmatter: "В образцах нет frontmatter: формат не предлагается",
  no_title_key: "В образцах нет ключа title: формат не предлагается, задайте поле заголовка сами",
  no_date_key: "Не нашли ключ даты (pubDate, date и др.): если схема сайта требует дату, добавьте ее",
  date_format_unclear: "Даты в образцах разного вида: проверьте «date» (ГГГГ-ММ-ДД) или «datetime»",
  unfilled_keys: "В статьях сайта есть ключи, которые мы не заполняем: если схема требует их, сборка упадет после слияния",
  url_unconfirmed: "Адрес статьи не подтвердился живой проверкой: откройте статью сайта и поправьте шаблон адреса",
  no_deploy_workflow: "Не нашли работу GitHub Actions по push в основную ветку: после слияния сайт может не обновиться сам",
  deploy_on_any_branch: "Работа сборки запускается по push в любую ветку: статья может выйти до слияния",
  tree_truncated: "Репозиторий очень большой, GitHub отдал дерево не целиком: каталог мог быть выбран неточно",
};

export function warningText(code: string): string {
  if (code.startsWith("format_")) return `Предложенный формат не прошел проверку сервера (${code}): поправьте его вручную`;
  return WARNING_TEXT[code] ?? `Предупреждение ${code}`;
}

const ERROR_TEXT: Record<string, string> = {
  no_access: "Клиент не сохранил доступ к репозиторию сайта.",
  needs_action: "Доступ к репозиторию сломан: клиент должен сохранить его заново.",
  no_site: "У клиента нет адреса сайта.",
  rate_limited: "К GitHub по этому клиенту обращались только что: повторите через 10 секунд.",
  busy: "Сейчас идут другие проверки GitHub: повторите через минуту.",
  reconnect_needed: "Сохраненный токен не читается: клиент должен сохранить доступ заново.",
  token_invalid: "GitHub не принял токен клиента: клиент должен сохранить новый.",
  repo_not_found: "Репозиторий не виден с этим токеном.",
  repo_moved: "Репозиторий переименован или перенесен: клиент должен сохранить доступ заново.",
  contents_unreadable: "Файлы репозитория не читаются этим токеном.",
  github_rate_limited: "GitHub временно ограничил запросы по этому ключу: повторите позже (до часа).",
  network: "GitHub не ответил: повторите позже.",
  unexpected: "GitHub ответил неожиданно: повторите позже.",
};

export function repoFormatErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "format") return `Сервер отклонил формат: ${e.data.detail ?? "неверная настройка"}.`;
    if (ERROR_TEXT[e.code]) return ERROR_TEXT[e.code];
  }
  return aiKeyErrorText(e);
}
