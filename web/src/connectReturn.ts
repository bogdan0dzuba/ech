// Возврат с согласия Яндекса или Google на тот шаг мастера, с которого человек начал (Issue #577), или на экран «Подключения»,
// если начал с него (Issue #695). Место помнится в sessionStorage этой вкладки: возврат идет на тот же адрес кабинета,
// поэтому сервер и cookie не нужны. Принимается только /connect или путь мастера вида /connect?step=<известный шаг>[&guided=1]:
// никакого произвольного адреса.
import type { Me } from "./api/types";
import { googleReturnNotice } from "./google";
import { WEBMASTER_RIGHTS, webmasterRights } from "./setup";

export type ConnectProvider = "yandex" | "google" | "github";

const KEY = "echo.connect.return.v1";
const TTL_MS = 15 * 60 * 1000;
const STEPS = ["site", "metrika", "webmaster", "google", "company", "access", "done"];
const PATH = new RegExp(`^/connect(\\?step=(${STEPS.join("|")})(&guided=1)?)?$`);
/** Экран «Подключения» (список, без шага мастера). */
export const CONNECTIONS_PATH = "/connect";

/** Канонический адрес шага мастера. Незнакомый шаг даст null: запоминать нечего. */
export function wizardPath(step: string, guided: boolean): string | null {
  return STEPS.includes(step) ? `/connect?step=${step}${guided ? "&guided=1" : ""}` : null;
}

/** Запомнить шаг перед уходом на согласие. Нет хранилища или неверный путь: молча без возврата на шаг (остается «Обзор»). */
export function rememberReturn(provider: ConnectProvider, path: string | null | undefined): void {
  try {
    if (!path || !PATH.test(path)) return;
    window.sessionStorage.setItem(KEY, JSON.stringify({ provider, path, at: Date.now() }));
  } catch {
    /* хранилище закрыто: возврат на «Обзор» с понятной плашкой */
  }
}

/** Забрать запомненный шаг (один раз). Чужой поставщик, старая запись или неверный путь: null. */
export function takeReturn(provider: ConnectProvider, now: number = Date.now()): string | null {
  try {
    const raw = window.sessionStorage.getItem(KEY);
    window.sessionStorage.removeItem(KEY);
    if (!raw) return null;
    const v = JSON.parse(raw) as { provider?: unknown; path?: unknown; at?: unknown };
    if (v.provider !== provider || typeof v.path !== "string" || typeof v.at !== "number") return null;
    if (now - v.at > TTL_MS || now < v.at) return null;
    return PATH.test(v.path) ? v.path : null;
  } catch {
    return null;
  }
}

/** Параметры возврата с согласия: ?connected=1, ?connected=google, ?connected=github[&choose=1], ?connect_error=<код>[&provider=google|github]. */
export const RETURN_PARAMS = ["connected", "connect_error", "provider", "choose"] as const;

export function returnProvider(params: URLSearchParams): ConnectProvider | null {
  if (params.get("connected") === "google") return "google";
  if (params.get("connected") === "github") return "github";
  if (params.get("connected") === "1") return "yandex";
  if (params.has("connect_error")) return params.get("provider") === "google" ? "google" : params.get("provider") === "github" ? "github" : "yandex";
  return null;
}

/** Адрес шага или экрана «Подключения» с теми же параметрами возврата: плашку об итоге покажет сам экран. */
export function pathWithReturn(path: string, params: URLSearchParams): string {
  const keep = new URLSearchParams();
  for (const k of RETURN_PARAMS) {
    const v = params.get(k);
    if (v !== null) keep.set(k, v);
  }
  return `${path}${path.includes("?") ? "&" : "?"}${keep.toString()}`;
}

/** Где показать итог возврата: «Обзор», мастер (короткая строка) или экран «Подключения» (выбор ниже на том же экране). */
export type ReturnPlace = "home" | "wizard" | "list";

/** Что сказать после подключения Яндекса. Что осталось по счетчику и сайту, говорят строки «Подключений» (Issue #577, #1206). */
export function yandexReturnNotice(me: Me, where: ReturnPlace): { ok: boolean; text: string } {
  if (where === "wizard") return { ok: true, text: "Яндекс подключен." };
  const counter = Boolean(me.site?.metrika_counter_id);
  const host = Boolean(me.site?.webmaster_host_id);
  // На самом экране «Подключения» не отправляем «на экран «Подключения»».
  const there = where === "list" ? " ниже" : " на экране «Подключения»";
  const rights = webmasterRights(me.site);
  // сайт выбран, но прав на него нет: «выбирать заново не нужно» звучало бы как «все готово»
  if (counter && host && rights && rights !== "ok" && rights !== "needs_confirm") return { ok: true, text: `Яндекс подключен, счетчик и сайт в Вебмастере выбраны. ${WEBMASTER_RIGHTS[rights].note}.` };
  if (counter && host && rights !== "needs_confirm") return { ok: true, text: "Яндекс подключен. Выбранные счетчик и сайт в Вебмастере сохранены, выбирать их заново не нужно." };
  // счетчик и сайт может найти, а права подтвердить сама «Настройка сайта» (Issue #1206): что осталось и кому, знают строки «Подключений»
  return { ok: true, text: `Яндекс подключен. Что осталось сделать, видно${there}.` };
}

/** Что сказать после подключения Google: в мастере короткая строка, на «Обзоре» то, что осталось выбрать. */
export function googleReturnText(me: Me, where: ReturnPlace): { ok: boolean; text: string } {
  const n = googleReturnNotice(me);
  if (where === "home" || !n.ok) return n;
  if (where === "list") return { ok: true, text: n.text.replace(/ в мастере подключения\.$/, " ниже.") };
  if (n.text.startsWith("Google подключен частично")) return { ok: true, text: n.text.replace(/ Сайт и ресурс можно выбрать в мастере подключения\.$/, "") };
  // «Google подключен» рядом со строкой «Search Console не подключен» читается как противоречие: называем, что осталось (Issue #892).
  const left = /Теперь выберите (.+) в мастере подключения\.$/.exec(n.text)?.[1];
  if (left) return { ok: true, text: `Доступ к Google выдан. Осталось выбрать ${left} ниже.` };
  return { ok: true, text: n.text.includes("мы его добавим") ? "Доступ к Google выдан." : "Google подключен." };
}

/** Возврат с GitHub: ?connected=github (репозиторий подключен) или ?connected=github&choose=1 (репозиториев несколько, выбирает клиент). */
export function githubReturnText(params: URLSearchParams): { ok: boolean; text: string } {
  return params.get("choose") === "1" ? { ok: true, text: "Приложение установлено. Выберите репозиторий сайта ниже." } : { ok: true, text: "Репозиторий подключен через приложение GitHub." };
}

// Выбор репозитория после установки: параметры возврата убирает экран, поэтому «нужно выбрать» помнится в этой вкладке.
// Список на сервере живет 10 минут, запись держим столько же (дольше смысла нет: сервер ответит 404 no_choice).
const CHOOSE_KEY = "echo.github.choose.v1";
const CHOOSE_TTL_MS = 10 * 60 * 1000;

/** Запомнить, что после возврата с GitHub нужно выбрать репозиторий (?connected=github&choose=1). */
export function markGithubChoose(now: number = Date.now()): void {
  try {
    window.sessionStorage.setItem(CHOOSE_KEY, String(now));
  } catch {
    /* хранилище закрыто: выбор можно начать кнопкой «Приложение уже установлено» */
  }
}

/** Ждет ли выбор репозитория (без снятия отметки: экран снимает ее сам, когда выбор сделан или список устарел). */
export function githubChoosePending(now: number = Date.now()): boolean {
  try {
    const raw = window.sessionStorage.getItem(CHOOSE_KEY);
    const at = raw === null ? NaN : Number(raw);
    return Number.isFinite(at) && now >= at && now - at <= CHOOSE_TTL_MS;
  } catch {
    return false;
  }
}

export function clearGithubChoose(): void {
  try {
    window.sessionStorage.removeItem(CHOOSE_KEY);
  } catch {
    /* нечего снимать */
  }
}
