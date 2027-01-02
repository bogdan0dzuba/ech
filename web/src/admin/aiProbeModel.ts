// «Замер нейросетей» (Issue #662): сумма выбора, что мешает включить, слова вместо кодов сервера.
import { ApiRequestError, type AiPanelDraft, type AiPanelIssue, type AiProbeClient, type AiProbeState } from "../api/types";
import { fmtDate } from "../ui/kit";
import { aiKeyErrorText } from "./aiKeysModel";

/** Рубли с округлением вверх: сумма на экране не меньше настоящей. */
export const rubUp = (kop: number) => `${Math.ceil(kop / 100).toLocaleString("ru-RU")} ₽`;

/** Цена выбора в копейках на клиента и всего в месяц; считается так же, как на сервере, он сверяет сумму до копейки. */
export function price(s: AiProbeState, picked: string[], perMonth: number): { client: number; month: number } {
  const client = s.systems.filter((x) => picked.includes(x.system)).reduce((a, x) => a + x.client_kop, 0) * perMonth;
  return { client, month: client * s.clients };
}

/** Что отметить при открытии: выбранное раньше, иначе все нейросети с ключом. */
export function firstPick(s: AiProbeState): string[] {
  const chosen = s.systems.filter((x) => x.chosen);
  return (chosen.length ? chosen : s.systems.filter((x) => x.key === "ok")).map((x) => x.system);
}

/** Почему включить нельзя; null: можно. */
export function blocker(s: AiProbeState, picked: string[], perMonth: number): string | null {
  if (!s.server_on) return "Платный замер выключен на сервере. Ключи и вопросы можно подготовить заранее.";
  const chosen = s.systems.filter((x) => picked.includes(x.system));
  if (!chosen.length) return "Отметьте хотя бы одну нейросеть.";
  const noKey = chosen.filter((x) => x.key !== "ok");
  if (noKey.length) return `Нужен ключ: ${noKey.map((x) => x.title).join(", ")}.`;
  if (price(s, picked, perMonth).client > s.client_cap_kop) return `Дороже предела ${rubUp(s.client_cap_kop)} на клиента в месяц. Снимите нейросеть или спрашивайте раз в месяц.`;
  if (s.clients === 0) return "Утвердите вопросы хотя бы у одного клиента.";
  return null;
}

/** Включенные нейросети, которым сейчас не задать вопрос: ключ не подошел или его удалили. */
export const waiting = (s: AiProbeState): string[] => s.launched ? s.systems.filter((x) => x.chosen && x.key !== "ok").map((x) => x.title) : [];

/** Что будет после включения. Потраченное в этом месяце входит в сумму, поэтому второй раз сразу могут не спросить. */
export function afterLaunch(s: AiProbeState): string {
  const stop = "Когда расход месяца дойдет до этой суммы, вопросы прекратятся.";
  return s.spent_kop > 0
    ? `${stop} В нее входят уже потраченные ${rubUp(s.spent_kop)}, поэтому часть вопросов может подождать следующего месяца.`
    : `${stop} Первые ответы появятся в «Нейросетях» клиента за один-два дня.`;
}

/** Экран показывает ровно то, что уже идет: подтверждать нечего. */
export function sameAsNow(s: AiProbeState, picked: string[], perMonth: number): boolean {
  const now = s.systems.filter((x) => x.chosen).map((x) => x.system);
  return s.launched && !s.budget_short && perMonth === s.per_month && now.length === picked.length && now.every((x) => picked.includes(x));
}

export function clientState(c: AiProbeClient): string {
  const words = c.draft ? (c.approved ? "Есть новый список, утвердите" : "Вопросы ждут утверждения") : c.approved ? "Вопросы утверждены" : "Вопросов нет";
  return c.last_done ? `${words}, замер ${fmtDate(c.last_done)}` : words;
}

const ISSUE: Record<string, string> = {
  no_brand: "Впишите название компании: без него не узнать, назвали ли ее.",
  no_domain: "У клиента не указан адрес сайта.",
  few_general: "Нужно не меньше 15 вопросов о нише.",
  many_branded: "Вопросов о компании больше 5, лишние уберите.",
  many_questions: "Вопросов больше 20, лишние уберите.",
  bad_text: "лишние пробелы или знаки",
  bad_text_length: "нужно от 12 до 300 знаков",
  duplicate_text: "повторяет другой вопрос",
  brand_in_general: "в вопросе о нише есть название или сайт компании, это подсказка нейросети",
  address_in_text: "в вопросе о нише есть адрес сайта",
  pii: "есть личные данные",
  no_brand_in_branded: "в вопросе о компании нет ее названия",
  branded_pii: "есть имя человека, его нельзя отправлять нейросети: уберите вопрос",
};

/** Замечание словами; номер вопроса как на экране. */
export function issueText(i: AiPanelIssue, questions: AiPanelDraft["questions"]): string {
  const num = (key: string) => questions.findIndex((q) => q.key === key) + 1;
  if (i.code === "brand_doubtful") return `«${i.value ?? ""}» похоже на описание, а не на название. Если компанию называют иначе, исправьте.`;
  if (i.code === "near_duplicate") return `Вопросы ${i.keys.map(num).join(" и ")} почти об одном.`;
  const words = ISSUE[i.code] ?? `не подходит (код: ${i.code.slice(0, 40)})`;
  return i.key ? `Вопрос ${num(i.key)}: ${words}.` : words;
}

const ERRORS: Record<string, string> = {
  super_admin_only: "Замером управляет только суперадмин.",
  reauth_required: "Подтвердите вход кодом из приложения и повторите.",
  server_off: "Платный замер выключен на сервере, включить его отсюда пока нельзя.",
  no_key: "У выбранной нейросети нет рабочего ключа. Проверьте его в «Ключах ИИ».",
  no_panels: "Утвердите вопросы хотя бы у одного клиента.",
  over_owner_cap: "Выбор дороже предела на клиента в месяц. Снимите нейросеть или спрашивайте раз в месяц.",
  changed: "Сумма изменилась, пока экран был открыт. Посмотрите новую и нажмите еще раз.",
  bad_system: "Такой нейросети больше нет в списке. Обновите страницу.",
  bad_value: "Отметьте нейросети и частоту.",
  not_found: "Клиента уже нет. Обновите страницу.",
  no_site: "У клиента нет сайта: вопросы готовятся по нему.",
  bad_site: "Адрес сайта клиента не читается. Проверьте его в карточке клиента.",
  draft_exists: "Вопросы уже подготовил кто-то другой, откройте клиента еще раз.",
  no_draft: "Этот список уже утвердили или удалили, откройте клиента еще раз.",
  too_many_questions: "В списке уже 30 вопросов. Сначала уберите лишний.",
  question_not_found: "Такого вопроса уже нет, откройте клиента еще раз.",
  panel_invalid: "Утвердить пока нельзя: исправьте замечания.",
  bad_text: "В вопросе лишние пробелы или знаки.",
  bad_text_length: "Вопрос должен быть от 12 до 300 знаков.",
  alias_bad: "В названии нет букв.",
  alias_short: "Название слишком короткое: оно найдется внутри чужих слов.",
  alias_org: "Одной формы вроде «ООО» мало, впишите само название.",
  alias_long: "Название слишком длинное.",
  too_many_aliases: "Слишком много названий, оставьте основные.",
};

export const probeErrorText = (e: unknown): string => (e instanceof ApiRequestError && ERRORS[e.code]) || aiKeyErrorText(e);
