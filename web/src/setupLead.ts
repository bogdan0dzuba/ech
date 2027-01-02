// Что идущая «Настройка сайта» говорит строкам Метрики и Вебмастера (Issue #1206, замечание 15). Пока она сама ищет и создает
// счетчик и подтверждает сайт, просить «выберите счетчик» нельзя: человек пойдет делать руками то, что делаем мы.
// Тот же порядок причин, что у карточки сотрудника на сервере (client_stage._setup_step). Слова причин в siteSetup.ts.
import type { Me, SiteSetup, SiteSetupNeed } from "./api/types";
import type { Loadable } from "./connections";
import { setupLine, SITE_SETUP_PATH } from "./siteSetup";
import { isOwner } from "./roles";
import { webmasterRights, yandex } from "./setup";

export interface SetupLead {
  note: string;
  /** То, что нужно от человека, без обещания сделать остальное самим. */
  ask: string;
  to: string;
  label: string;
  /** От человека сейчас ничего не нужно. */
  self: boolean;
  /** Мы можем не справиться сами (сайт не читается, настройка остановилась): ручной путь на шаге не прячем. */
  manual: boolean;
}

/** Причины, которые касаются только счетчика и только Вебмастера. Остальные, в том числе незнакомые, держат обе строки. */
const COUNTER = ["choose_counter", "counter_in_other_project", "create_counter", "grant_counter_write", "grant_counter_reading", "grant_counter_goals", "foreign_counter", "counter_maybe", "counter_shared", "counter_failed", "counter_unknown", "counter_no_access", "counter_other_address"];
const WEBMASTER = ["grant_webmaster", "webmaster_limit", "webmaster_other_code", "add_webmaster"];
/** Ждем код на сайте: счетчик к этому времени уже выбран, а Вебмастер подтвердится, когда код появится. */
const CODE = ["install_code", "install_plugin", "allow_plugin", "plugin_blocked", "plugin_other_values", "reconnect_wordpress", "reconnect_repo", "close_repo_pr", "approve_repo_pr", "code_not_visible"];
/** Отметка прошлого прохода (доступ уже есть) и блог: этих строк не касаются. */
const ASIDE = ["connect_yandex", "blog_old_counter"];
/** Главная не прочитана. */
const UNREAD = ["site_closed", "site_no_https"];
/** После этих шагов мы продолжим сами, поэтому рядом говорим, что сделаем. */
const THEN_US = ["check_account", ...UNREAD];

/** Счетчик выбирает или заводит человек, и шаг «Метрика» для этого и есть. */
const byHand = (n: SiteSetupNeed): boolean =>
  n.code === "choose_counter" || n.code === "counter_in_other_project" || n.code === "add_webmaster" || (n.code === "create_counter" && (n.reason === "list_full" || (n.reason === "manual" && !n.link)));

const join = (...parts: string[]) => parts.filter(Boolean).join(". ");
const act = (ask: string, manual = false, ours = ""): SetupLead => ({ note: join(ours, ask), ask, to: SITE_SETUP_PATH, label: "Что сделать", self: false, manual });
const wait = (note: string): SetupLead => ({ note, ask: note, to: SITE_SETUP_PATH, label: "Посмотреть", self: true, manual: false });

/** Может ли ответ настройки изменить строки Метрики и Вебмастера: иначе его не запрашиваем и не ждем. */
export function setupMatters(me: Me): boolean {
  const s = me.site;
  if (!s || yandex(me)?.status !== "connected") return false;
  const rights = webmasterRights(s);
  return !s.metrika_counter_id || !s.webmaster_host_id || rights === "needs_confirm" || rights === "setup" || rights === "checking";
}

/** Настройка этого сайта, если она идет или остановилась по сроку. Остановленное обслуживание и чужой ответ не в счет. */
function going(me: Me, s: SiteSetup | null): s is SiteSetup {
  return s !== null && s.site === me.site?.url && s.yandex && !s.held && (s.status === "active" || s.status === "expired") && yandex(me)?.status === "connected";
}

/** Разрешено ли нам писать в аккаунт Яндекса: действие в согласии, право выдано (по ссылке его дает сам клиент). */
function may(me: Me, s: SiteSetup, action: string, scope: string): boolean {
  const ya = yandex(me);
  const allowed = ya?.delegated ? ya.scopes.includes("metrika:write") : s.consent?.source === "owner";
  return Boolean(allowed && ya?.scopes.includes(scope) && s.consent?.actions.includes(action));
}

/** Счетчик еще не выбран. null: настройка его не ведет или выбирает человек, действуют прежние слова. */
export function metrikaLead(me: Me, s: SiteSetup | null): SetupLead | null {
  if (!going(me, s) || me.site?.metrika_counter_id) return null;
  if (s.status === "expired") return act(setupLine("expired"), true);
  const ours = may(me, s, "counter_create", "metrika:write") ? "Счетчик найдем или создадим сами" : "Ищем счетчик в аккаунте Яндекса";
  const need = s.needs.find((n) => ![...WEBMASTER, ...CODE, ...ASIDE].includes(n.code));
  if (!need) return wait(ours);
  if (need.code === "counter_unknown") return wait("Проверяем, создался ли счетчик");
  if (byHand(need)) return null;
  return act(setupLine(need.code), UNREAD.includes(need.code), THEN_US.includes(need.code) ? ours : "");
}

/**
 * Настройка еще не запущена, а создать счетчик и добавить сайт она может сама: шаг зовет к ней, а не к ручной инструкции.
 * Права писать в аккаунт может еще не быть, его спросит сама настройка: поэтому «дайте разрешение», а не «создадим».
 * Доступ по ссылке дает клиент, а не тот, кто на экране: там прежние слова.
 * later: человек идет по мастеру, запуск ждет на последнем шаге, сейчас от него ничего не нужно.
 */
export function startLead(me: Me, s: SiteSetup | null, action: "counter_create" | "webmaster_add", later = false): SetupLead | null {
  if (!s || s.site !== me.site?.url || s.status !== "off" || s.held || !s.yandex || !isOwner(me)) return null;
  const ya = yandex(me);
  if (ya?.status !== "connected" || ya.delegated || !s.offer.actions.some((a) => a.code === action)) return null;
  const counter = action === "counter_create";
  const what = counter ? "Счетчика для этого сайта не нашли. Создавать его самому не нужно" : "Этого сайта в Вебмастере нет. Добавлять его самому не нужно";
  const note = `${what}: ${later ? "на последнем шаге " : ""}нажмите «Настроить сайт» и дайте разрешение, остальное сделаем мы`;
  return { note, ask: note, to: SITE_SETUP_PATH, label: "Настроить сайт", self: later, manual: counter };
}

/** Сайт в Вебмастере не выбран или не подтвержден. Подтвержденные раньше и потерянные права настройка не проверяет. */
export function webmasterLead(me: Me, s: SiteSetup | null): SetupLead | null {
  if (!going(me, s) || s.steps.webmaster) return null;
  const rights = webmasterRights(me.site);
  const added = Boolean(me.site?.webmaster_host_id);
  const need = s.needs.find((n) => ![...COUNTER, ...ASIDE].includes(n.code));
  const checking = rights === "checking" && s.status === "active";
  // Яндекс уже проверяет код: итог настройка прочитает сама (№1206, замечание 56). Ждет человека: говорим его шаг, как обычно
  if (added && checking && !need) return wait("Яндекс проверяет права на сайт, это обычно недолго. Итог узнаем сами");
  if (added && !checking && rights !== "needs_confirm" && rights !== "setup") return null;
  if (s.status === "expired") return act(setupLine("expired"), true);
  const ours = added ? "Сайт есть в Вебмастере, осталось подтвердить" : may(me, s, "webmaster_add", "webmaster:verify") ? "Сайт добавим в Вебмастер сами" : "Ищем сайт в Вебмастере";
  if (!need) return wait(ours);
  if (byHand(need)) return null;
  if (CODE.includes(need.code)) return act(join(ours, added ? "Ждем код на сайте" : ""), true);
  return act(setupLine(need.code), UNREAD.includes(need.code), added || THEN_US.includes(need.code) ? ours : "");
}

export interface SetupLeads {
  metrika: SetupLead | "loading" | null;
  webmaster: SetupLead | "loading" | null;
}
/** Ответ о настройке для обеих строк. Еще идет: не мелькаем «осталось выбрать». Не получен: действуют прежние слова. */
export function setupLeads(me: Me, load: Loadable<SiteSetup | null> | undefined): SetupLeads {
  if (!load || load.status === "failed" || !setupMatters(me)) return { metrika: null, webmaster: null };
  if (load.status === "ready") return { metrika: metrikaLead(me, load.data), webmaster: webmasterLead(me, load.data) };
  const rights = webmasterRights(me.site);
  return { metrika: me.site?.metrika_counter_id ? null : "loading", webmaster: !me.site?.webmaster_host_id || rights === "needs_confirm" || rights === "setup" || rights === "checking" ? "loading" : null };
}
export const LEAD_LOADING = "Проверяем ход настройки сайта";
