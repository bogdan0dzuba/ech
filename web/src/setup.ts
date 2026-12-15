import type { Connection, Me } from "./api/types";

/** unknown: сервер этого не сообщает. Такой шаг не считается ни сделанным, ни оставшимся. */
export type StepState = "done" | "todo" | "attention" | "unknown" | "skipped";
export interface SetupStep {
  id: "login" | "site" | "metrika" | "webmaster" | "access" | "brief";
  title: string;
  state: StepState;
  /** Что видит клиент под названием шага. */
  note: string;
}

/** Как назвать вошедшего: логин Яндекса, иначе почта, иначе имя. */
export function loginName(me: Me): string {
  return me.user.yandex_login ?? me.user.email ?? me.user.display_name;
}

/** Строка для вошедшего по почте, у которого нет подключения Метрики и Вебмастера. */
export const EMAIL_USER_YANDEX_HINT = "Чтобы подключить Метрику и Вебмастер, войдите в Яндекс ID на следующем шаге: тот аккаунт, где ваш счетчик Метрики.";
export function needsYandexHint(me: Me): boolean {
  return !me.user.yandex_linked && yandex(me)?.status !== "connected";
}

export function yandex(me: Me): Connection | undefined {
  return me.connections.find((c) => c.provider === "yandex");
}

const REASON_TEXT: Record<string, string> = {
  scopes_missing: "При подключении Яндекса выданы не все права. Подключите заново и разрешите доступ к Метрике и Вебмастеру.",
  refresh_rejected: "Доступ к Яндексу перестал работать: его отозвали в настройках Яндекс ID или истек срок. Подключите заново.",
  no_refresh_token: "Доступ к Яндексу перестал работать. Подключите заново.",
  api_rejected: "Метрика или Вебмастер не принимают доступ. Подключите заново тем Яндекс-аккаунтом, где ваш счетчик и сайт.",
};

/** Плашка «Подключить заново» (Issue #111): только когда сервер сказал «нужно действие». Писем клиенту не шлем. */
export function reconnectNotice(me: Me): { text: string; canReconnect: boolean } | null {
  const ya = yandex(me);
  if (ya?.status !== "action_required") return null;
  const owner = me.membership_role === "owner";
  const text = REASON_TEXT[ya.reason ?? ""] ?? "Доступ к Яндексу перестал работать. Подключите заново.";
  return { text: owner ? text : `${text} Подключить заново может владелец проекта.`, canReconnect: owner };
}

/** Шаги запуска по docs/CABINET.md, раздел 1. Состояние берется только из ответа сервера. */
export function computeSteps(me: Me, opts: { briefFilled: boolean | null; skipped?: ReadonlySet<string> }): SetupStep[] {
  const ya = yandex(me);
  const yaOk = ya?.status === "connected";
  const yaBad = ya && (ya.status === "error" || ya.status === "action_required" || ya.status === "revoked");
  const site = me.site;
  const bySite = (ok: boolean, what: string): Pick<SetupStep, "state" | "note"> => {
    if (!yaOk) return { state: yaBad ? "attention" : "todo", note: ya?.status === "revoked" ? "Доступ к Яндексу отозван: подключите заново" : yaBad ? "Нужно действие: проверьте подключение Яндекса" : "Нужен доступ к Метрике и Вебмастеру: подключите Яндекс в настройках" };
    return ok ? { state: "done", note: what } : { state: "todo", note: "Выберите на экране «Подключения»" };
  };
  // Пропущенное клиентом не считается «не сделано» (Issue #437): так и показываем, подключить можно позже. Проблемное (отозван доступ) не прячем.
  const skipIfTodo = (id: string, s: Pick<SetupStep, "state" | "note">): Pick<SetupStep, "state" | "note"> =>
    opts.skipped?.has(id) && s.state === "todo" ? { state: "skipped", note: "Пропущено, можно подключить позже" } : s;
  return [
    { id: "login", title: me.user.yandex_login ? "Вход через Яндекс ID" : me.user.email ? "Вход по почте" : "Вход", state: "done", note: `Вы вошли как ${loginName(me)}` },
    { id: "site", title: "Сайт и движок", state: site ? "done" : "todo", note: site ? site.url : "Адрес сайта и на чем он сделан" },
    { id: "metrika", title: "Яндекс Метрика", ...skipIfTodo("metrika", bySite(Boolean(site?.metrika_counter_id), `Счетчик ${site?.metrika_counter_id ?? ""}`)) },
    { id: "webmaster", title: "Яндекс Вебмастер", ...skipIfTodo("webmaster", bySite(Boolean(site?.webmaster_host_id), "Сайт выбран")) },
    { id: "access", title: "Доступ к сайту для публикации", state: "unknown", note: site?.engine === "wordpress" ? "Пароль приложения WordPress: статус и проверка на шаге «Доступ»" : "Инструкция под ваш движок сайта. Кабинет не видит, выдан ли доступ" },
    {
      id: "brief",
      title: "Бриф о компании",
      state: opts.briefFilled === null ? "unknown" : opts.briefFilled ? "done" : "todo",
      note: opts.briefFilled === null ? "Нет данных" : opts.briefFilled ? "Заполнен" : "Расскажите о компании, услугах и тоне текстов",
    },
  ];
}
