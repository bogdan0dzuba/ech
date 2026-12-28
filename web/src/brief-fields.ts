import { ApiRequestError, BRIEF_CHANNELS, type BriefChannel, type BriefField, type BriefData } from "./api/types";
import { errorText } from "./errors";

/** Куда попадает поле (docs/ARCHITECTURE.md, «Бриф клиента»): в облачный бриф для ИИ-автора или остается на сервере в России. */
export type Where = "cloud" | "server";

export interface FieldDef {
  id: BriefField;
  label: string;
  hint?: string;
  multiline?: boolean;
  where: Where;
  required?: boolean;
  placeholder?: string;
  /** Поле каналов: вместо текста флажки (значение это коды через запятую, «tg, vk»). */
  channels?: boolean;
  /** Предел в знаках. Те же числа, что LIMITS и DEFAULT_LIMIT в app/echo_api/brief.py (их сверяет test_limits_match_web_contract). */
  limit: number;
}
export interface SectionDef {
  id: string;
  title: string;
  lead: string;
  fields: FieldDef[];
}

export const BRIEF_SECTIONS: SectionDef[] = [
  {
    id: "company",
    title: "О компании",
    lead: "Без личных имен, телефонов, почты и ИНН.",
    fields: [
      { id: "company", label: "Чем занимается компания", where: "cloud", required: true, multiline: true, placeholder: "Например: монтаж и обслуживание вентиляции для складов и цехов", limit: 5000 },
      { id: "services", label: "Услуги и товары", where: "cloud", required: true, multiline: true, hint: "Главные, по порядку важности", limit: 5000 },
      { id: "price_note", label: "Цены и как о них говорить", where: "cloud", multiline: true, hint: "Например «монтаж от 7 500 руб за точку». Других сумм в статьях не будет.", limit: 2000 },
      { id: "audience", label: "Кто ваши клиенты", where: "cloud", multiline: true, limit: 5000 },
      { id: "regions", label: "Регионы работы", where: "cloud", required: true, placeholder: "Челябинск, Екатеринбург", limit: 5000 },
    ],
  },
  {
    id: "experience",
    title: "Опыт и источники",
    lead: "Вместо имен роли: «главный инженер», «клиент из пищевой отрасли».",
    fields: [
      { id: "experience", label: "Опыт компании", where: "cloud", multiline: true, hint: "Сколько лет, типовые задачи, свои цифры с датой: «с 2010 года», «120 объектов на 01.12.2026».", limit: 5000 },
      { id: "sources", label: "Разрешенные источники фактов", where: "cloud", multiline: true, hint: "Страницы, документы, нормативные акты. Каждый с новой строки.", limit: 5000 },
      { id: "topic", label: "Тематика", where: "cloud", hint: "Медицину, право, финансы и безопасность назовите прямо: такие тексты проверяет ваш специалист.", limit: 1000 },
    ],
  },
  {
    id: "market",
    title: "Рынок и цель",
    lead: "Для выбора тем.",
    fields: [
      { id: "competitors", label: "Конкуренты (адреса сайтов)", where: "cloud", multiline: true, limit: 5000 },
      { id: "goal", label: "Чего хотите от сайта", where: "cloud", multiline: true, hint: "Например: больше заявок на монтаж. Позиции и трафик мы не обещаем.", limit: 5000 },
    ],
  },
  {
    id: "rules",
    title: "Тон и правила",
    lead: "Как писать и о чем молчать.",
    fields: [
      { id: "tone", label: "Тон текстов", where: "cloud", multiline: true, placeholder: "Спокойно, по делу, без восклицаний", limit: 5000 },
      { id: "banned_words", label: "Слова и обещания, которых не должно быть", where: "cloud", multiline: true, limit: 5000 },
      { id: "facts", label: "Факты и ограничения о компании", where: "cloud", multiline: true, hint: "Лицензии, сроки, гарантии, чего вы не делаете", limit: 5000 },
    ],
  },
  {
    id: "channels",
    title: "Каналы публикации",
    lead: "Куда, кроме сайта, готовить анонсы.",
    fields: [
      { id: "channels", label: "Дополнительные каналы", where: "cloud", channels: true, hint: "Без подключенного канала анонс публикуете сами. После смены каналов согласованный план месяца нужно согласовать заново.", limit: 60 },
    ],
  },
  {
    id: "contact",
    title: "Контакт для связи",
    lead: "Хранится на сервере в России, ИИ-автору не передается.",
    fields: [
      { id: "contact_name", label: "Имя контактного лица", where: "server", limit: 200 },
      { id: "contact_phone", label: "Телефон", where: "server", limit: 50 },
      { id: "contact_email", label: "Почта", where: "server", limit: 200 },
    ],
  },
];

/**
 * Знаков в тексте так, как их считает сервер (`clean` в brief.py, `pii.strip_invisible`): кодовые точки (эмодзи это один
 * знак), пробелы по краям и невидимые знаки не в счет, \r\n это один знак. Не считаются управляющие и форматирующие знаки
 * (в том числе знаки-теги), селекторы начертания, пустышки хангыля и Брайля. Знаки, которых браузер еще не знает, здесь
 * считаются: насчитать меньше сервера нельзя.
 */
const INVISIBLE = /(?![\n\t])[\p{Cc}\p{Cf}\p{Co}\p{Cs}\u034F\u115F\u1160\u17B4\u17B5\u180B-\u180F\u2800\u3164\uFFA0\uFE00-\uFE0F\u{E0100}-\u{E01EF}]/gu;
export function textLength(value: string): number {
  return [...value.replace(/\r\n|[\r\u0085\u2028\u2029]/g, "\n").replace(INVISIBLE, "").trim()].length;
}

/** Предел всего брифа в знаках (MAX_TOTAL на сервере): сумма по всем полям. */
export const BRIEF_TOTAL_LIMIT = 40000;

/** Подпись поля в тексте ошибки: «Чем занимается компания» (из раздела «О компании»). */
function fieldTitle(id: string): string | null {
  const f = ALL_FIELDS.find((x) => x.id === id);
  return f ? `«${f.label}»` : null;
}

/** Что не так с полем, если текст длиннее предела: готовая фраза или null. */
export function overLimitText(f: FieldDef, value: string): string | null {
  const n = textLength(value);
  if (n <= f.limit) return null;
  return `Слишком длинный текст: ${n} знаков, можно не больше ${f.limit}. Сократите на ${n - f.limit}.`;
}

/**
 * Текст ошибки сохранения брифа: называет поле и причину (сервер отвечает 422 с кодом, полем и пределом). Незнакомое
 * (сеть, сессия, сервер) отдает общему errorText.
 */
export function briefErrorText(e: unknown): string {
  if (e instanceof ApiRequestError && e.status === 422) {
    const title = e.data.field ? fieldTitle(e.data.field) : null;
    const where = title ? `Поле ${title}: ` : "";
    if (e.code === "too_long") return `${where}слишком длинный текст${e.data.limit ? `, можно не больше ${e.data.limit} знаков` : ""}. Сократите его и сохраните еще раз.`;
    if (e.code === "too_large") return `Весь бриф получился длиннее ${BRIEF_TOTAL_LIMIT} знаков. Сократите самые длинные поля и сохраните еще раз.`;
    if (e.code === "bad_value") return title ? `Поле ${title}: значение не подходит. Уберите необычные знаки и сохраните еще раз.` : "Одно из значений не подходит. Уберите необычные знаки и сохраните еще раз.";
    if (e.code === "unknown_field") return "Страница устарела: обновите ее и повторите.";
    if (e.code === "invalid_request") return "Запрос не принят. Обновите страницу и повторите.";
  }
  return errorText(e);
}

/** Названия каналов в форме и в карточке «Бриф для ИИ-автора». Коды те же, что в scripts/check_articles.py. */
export const CHANNEL_LABELS: Record<BriefChannel, string> = {
  tg: "Telegram",
  max: "MAX",
  vk: "ВКонтакте",
  ok: "Одноклассники",
  dzen: "Дзен",
};

/** «tg, vk» в набор кодов; незнакомое отбрасывается (сервер все равно проверит значение сам). */
export function parseChannels(value: string | undefined): BriefChannel[] {
  const have = new Set((value ?? "").toLowerCase().split(/[\s,;]+/));
  return BRIEF_CHANNELS.filter((c) => have.has(c));
}

/** Набор кодов в каноническую строку, в том же порядке, что на сервере. */
export function joinChannels(codes: readonly BriefChannel[]): string {
  return BRIEF_CHANNELS.filter((c) => codes.includes(c)).join(", ");
}

export const ALL_FIELDS: FieldDef[] = BRIEF_SECTIONS.flatMap((s) => s.fields);
export const REQUIRED_FIELDS = ALL_FIELDS.filter((f) => f.required);

/** Бриф считается заполненным, когда есть все обязательные поля. Неизвестно (нет данных) решает вызывающий. */
export function briefFilled(data: BriefData): boolean {
  return REQUIRED_FIELDS.every((f) => (data[f.id] ?? "").trim().length > 0);
}

/**
 * Личные данные в полях, которые уходят в облако. Это первая подсказка клиенту, а не защита:
 * белый список полей и проверка на сервере остаются главными (docs/ARCHITECTURE.md).
 */
export function piiFindings(text: string): string[] {
  const found: string[] = [];
  if (/[\w.+-]+@[\w-]+\.[\w.-]+/.test(text)) found.push("похоже на адрес почты");
  const digits = text.replace(/[\s()\-.]/g, "");
  if (/(?:\+7|8)\d{10}(?!\d)/.test(digits) || /(?:^|\D)\d{11}(?!\d)/.test(digits)) found.push("похоже на номер телефона");
  if (/(?:^|\D)(?:\d{10}|\d{12})(?!\d)/.test(text.replace(/[\s-]/g, "")) && /ИНН/i.test(text)) found.push("похоже на ИНН");
  if (/(?:^|[^А-Яа-яЁё])[А-ЯЁ][а-яё]{2,}[ \t]+[А-ЯЁ][а-яё]*(?:ович|евич|ьич|овна|евна|ична)(?![а-яё])/.test(text)) found.push("похоже на имя и отчество");
  return found;
}
