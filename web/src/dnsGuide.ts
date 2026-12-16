// Инструкция «добавьте записи домена» для человека и текст-задание для ИИ-ассистента или помощника (кнопка «Скопировать для ИИ»).
// Чистые функции: экран (BlogCard, WebmasterVerify) только показывает результат. Данные только из ответа нашего API:
// имя блога, записи, состояние проверки. Секретов здесь нет: код подтверждения (TXT, CNAME) после добавления виден всем
// в записях домена, это не пароль. Персональных данных (имя, почта, телефон клиента) в тексте задания нет.
import type { BlogRecord, BlogView, WebmasterMethod, WebmasterStatus } from "./api/types";
import { domainOf } from "./guides-template";

export type RecordKey = "a" | "txt" | "cname";

/** Одна запись для показа: короткое имя (как вводится в большинстве панелей) и полное. short null: имя не внутри зоны, показываем только полное. */
export interface GuideRecord {
  key: RecordKey;
  type: string;
  full: string;
  short: string | null;
  value: string;
}

const clean = (s: string) => s.trim().toLowerCase().replace(/\.$/, "");

/**
 * Зона, относительно которой панель дописывает имя записи. Провайдер из пробы знает зону точно (например shop.example.ru
 * лежит в зоне example.ru); без пробы берем домен сайта без www. Имя блога вне зоны: зоны нет, показываем полное имя.
 */
export function zoneFor(host: string | null, providerZone: string | null, siteUrl: string | null): string | null {
  if (!host) return null;
  const h = clean(host);
  for (const z of [providerZone, domainOf(siteUrl)]) {
    if (!z) continue;
    const zone = clean(z);
    if (zone && (h === zone || h.endsWith(`.${zone}`))) return zone;
  }
  return null;
}

/** Короткое имя записи: полное имя без зоны в конце; имя самой зоны пишется «@». */
export function shortName(full: string, zone: string | null): string | null {
  if (!zone) return null;
  const f = clean(full);
  if (f === zone) return "@";
  return f.endsWith(`.${zone}`) ? f.slice(0, -(zone.length + 1)) : null;
}

export function guideRecord(key: RecordKey, rec: BlogRecord, zone: string | null): GuideRecord {
  return { key, type: rec.type, full: clean(rec.name), short: shortName(rec.name, zone), value: rec.value };
}

const keyOf = (rec: BlogRecord): RecordKey => (rec.type === "CNAME" ? "cname" : rec.type === "TXT" ? "txt" : "a");
export const guideRecords = (rows: BlogRecord[], zone: string | null): GuideRecord[] => rows.map((r) => guideRecord(keyOf(r), r, zone));

/** Зачем запись, простыми словами. */
export const PURPOSE: Record<RecordKey, string> = {
  a: "Адрес блога: ведет имя блога на наш сервер",
  txt: "Подтверждение, что домен ваш",
  cname: "Адрес блога и подтверждение, что домен ваш, одной записью",
};

/** Состояние одной записи после проверки. Нет ответа проверки = «нет данных», не «не найдена». */
export type RowState = "unchecked" | "no_data" | "found" | "missing" | "wrong" | "conflict";

export const ROW_STATE: Record<RowState, { label: string; tone?: "ok" | "warn" | "crit" }> = {
  unchecked: { label: "еще не проверяли" },
  no_data: { label: "нет данных" },
  found: { label: "найдена", tone: "ok" },
  missing: { label: "не найдена", tone: "warn" },
  wrong: { label: "неверное значение", tone: "crit" },
  conflict: { label: "мешает другая запись", tone: "crit" },
};

/** Замечания проверки, которые относятся к строке записи (остальные, например про сертификат, показываются под проверкой). */
export const ROW_PROBLEMS = new Set(["a_missing", "a_wrong", "aaaa_present", "cname_present"]);

/**
 * Состояние строки по ответу проверки (docs/CLIENT-BLOG.md, blog_dns.check_dns). Подтверждение владения запоминается
 * сервером: подтвержденная запись остается «найдена». Про запись TXT сервер сообщает только «подтверждено или нет»,
 * поэтому «не найдена» у нее значит и «нет такой», и «значение другое» (подсказка говорит об обоих).
 */
export function rowState(view: Pick<BlogView, "ownership" | "dns">, key: RecordKey): RowState {
  const own = view.ownership;
  const checked = Boolean(view.dns.checked_at);
  const p = new Set(view.dns.problems);
  if (key === "txt") {
    if (own.verified && own.method !== "cname") return "found";
    if (!checked) return "unchecked";
    return view.dns.status === null ? "no_data" : "missing";
  }
  const verifiedHere = key === "cname" ? own.verified && own.method === "cname" : false;
  if (!checked) return verifiedHere ? "found" : "unchecked";
  if (view.dns.status === null) return verifiedHere ? "found" : "no_data";
  if (key === "cname") {
    if (p.has("cname_present")) return "wrong";
    if (p.has("a_missing")) return "missing";
    if (p.has("a_wrong") || p.has("aaaa_present")) return "conflict";
    return own.verified && own.method === "cname" ? "found" : "missing";
  }
  if (p.has("a_missing")) return "missing";
  if (p.has("a_wrong")) return "wrong";
  if (p.has("aaaa_present") || p.has("cname_present")) return "conflict";
  return "found";
}

/** Что делать с этой строкой, простыми словами. Технические названия только в скобках «для специалиста». */
export function rowHint(state: RowState, rec: GuideRecord, zone: string | null, problems: string[]): string | null {
  switch (state) {
    case "missing": {
      const twice = zone && rec.short && rec.short !== "@" ? ` Частая ошибка: домен в имени повторился дважды (${rec.full}.${zone}). Тогда введите короткое имя.` : "";
      const value = rec.key === "txt" ? " Если запись уже есть, сверьте значение: его нужно скопировать целиком, без пробелов." : "";
      return `Запись пока не видна. Если вы ее только что добавили, подождите 15-30 минут и проверьте снова: изменения доходят до суток.${value}${twice}`;
    }
    case "wrong":
      return rec.key === "cname"
        ? "У этого имени есть запись, но она ведет на другой адрес. Поставьте значение из поля «Значение» (для специалиста: запись CNAME на другое имя)."
        : "Запись есть, но указывает не на наш сервер или адресов несколько. Оставьте одно значение из поля «Значение».";
    case "conflict":
      return problems.includes("aaaa_present")
        ? "У этого имени есть лишняя запись, из-за нее защищенное соединение не выпустится. Удалите ее (для специалиста: запись AAAA, адрес IPv6) или напишите нам, если без нее нельзя."
        : "У этого имени есть другая запись, ее нужно удалить: вместо нее нужна эта (для специалиста: запись CNAME на другое имя или лишний адрес).";
    case "no_data":
      return "Проверка не получила ответа. Это не значит, что запись неверна: повторите через пару минут.";
    default:
      return null;
  }
}

const nameLine = (r: GuideRecord) => (r.short && r.short !== r.full ? `${r.short} (если панель просит полное имя: ${r.full})` : r.full);
const CLOUDFLARE_LINE = "Если домен в Cloudflare: прокси выключен, режим «DNS only» (серое облако). С оранжевым облаком блог не подключится.";

function recordBlock(n: number, r: GuideRecord): string {
  const lines = [`Запись ${n}. ${PURPOSE[r.key]}`, `- Тип: ${r.type}`, `- Имя: ${nameLine(r)}`, `- Значение: ${r.value}`, "- Время жизни (TTL): по умолчанию"];
  if (r.key === "txt") lines.push("- Кавычки вокруг значения не добавляй; если панель поставила их сама, это нормально.");
  if (r.key === "cname") lines.push("- Точка в конце значения нужна; если панель ее не принимает, убери только точку.");
  if (r.key !== "txt") lines.push(`- ${CLOUDFLARE_LINE}`);
  return lines.join("\n");
}

function checkLine(r: GuideRecord): string {
  const want = r.key === "txt" ? `"${r.value}"` : r.key === "cname" ? r.value : `${r.value} (только этот адрес)`;
  return `  dig +short ${r.type} ${r.full} @1.1.1.1    ожидается: ${want}`;
}

export interface BlogTaskInput {
  host: string;
  zone: string | null;
  rows: GuideRecord[];
  /** Запасной путь для основной записи CNAME: две записи A и TXT. */
  spare: GuideRecord[] | null;
  /** Название компании, где настроен домен, если проба его определила. */
  provider: string | null;
}

/** Текст-задание для ИИ-ассистента или помощника владельца домена: что за домен, какие записи, что не менять, как проверить. */
export function blogAiTask(t: BlogTaskInput): string {
  const domain = t.zone ?? t.host;
  const where = t.provider ? `в панели ${t.provider}, где управляются записи домена ${domain} (так показала наша проверка)` : `в панели, где управляются записи домена ${domain} (это может быть регистратор, хостинг или Cloudflare)`;
  const cname = t.rows.some((r) => r.key === "cname");
  const count = t.rows.length === 1 ? "одну запись" : `${t.rows.length} записи`;
  const out: string[] = [
    `Задание: добавить записи домена для блога на поддомене ${t.host}`,
    "",
    `Зачем. Сервис Echo AI будет выкладывать статьи блога по адресу https://${t.host}/ (страницы блога раздает Echo AI, основной сайт не меняется). Для этого у домена ${domain} нужно добавить ${count}. Записи добавляются ${where}.`,
    "Пароли, ключи и доступ к кабинету Echo AI для этого не нужны: не запрашивай и не передавай их. Значения ниже не секретные, после добавления их видно всем.",
    "",
    "Добавь (значения копируй точно и целиком):",
    "",
    t.rows.map((r, i) => recordBlock(i + 1, r)).join("\n\n"),
  ];
  if (cname && t.spare && t.spare.length > 0) {
    out.push("", "Если у этого имени нельзя добавить запись CNAME, вместо нее добавь две записи:", "", t.spare.map((r, i) => recordBlock(i + 1, r)).join("\n\n"));
  }
  out.push(
    "",
    "Нельзя:",
    "- менять или удалять существующие записи домена, серверы имен (NS), почтовые записи (MX, SPF, DKIM, DMARC) и записи самого домена;",
    cname
      ? `- держать у имени ${t.host} другие записи (A, AAAA, TXT, MX): запись CNAME с ними несовместима. Если они уже есть, ничего не удаляй, сообщи владельцу домена;`
      : `- держать у имени ${t.host} записи AAAA или CNAME. Если они уже есть, ничего не удаляй, сообщи владельцу домена;`,
    "- менять записи CAA. Если у домена они есть, они должны разрешать letsencrypt.org; если не разрешают, сообщи владельцу домена.",
    "",
    "Проверка (изменения доходят от нескольких минут до суток):",
    ...t.rows.map(checkLine),
  );
  if (!cname) out.push(`  dig +short AAAA ${t.host} @1.1.1.1    ожидается: пустой ответ`);
  out.push(
    "Если команды dig нет: nslookup -type=<тип> <имя> 1.1.1.1",
    "",
    "Когда записи видны, владелец нажимает «Проверить запись» в кабинете Echo AI, в карточке «Блог на вашем поддомене».",
    "",
    "Отчет: какие записи добавлены (тип, имя, значение), вывод проверки, что не получилось и почему.",
  );
  return out.join("\n");
}

/** Хост сайта для заданий Вебмастера: где Яндекс проверяет код (может быть с www или поддоменом). */
const hostOfUrl = (url: string | null) => {
  if (!url) return null;
  try {
    return new URL(url).hostname.toLowerCase();
  } catch {
    return null;
  }
};

/** Текст-задание для подтверждения прав в Яндекс Вебмастере выбранным способом. null: для способа нет данных от Яндекса. */
export function webmasterAiTask(st: Pick<WebmasterStatus, "instructions" | "host_url" | "site">, method: WebmasterMethod): string | null {
  const i = st.instructions;
  const site = st.host_url ?? st.site;
  if (!i || !site) return null;
  const head = (how: string) => [`Задание: подтвердить права на сайт ${site} в Яндекс Вебмастере (${how})`, ""];
  const tail = [
    "",
    "Пароли, ключи и доступ к кабинетам Яндекса и Echo AI для этого не нужны: не запрашивай и не передавай их. Код подтверждения не секретный.",
    "Когда проверка проходит, владелец нажимает «Я разместил, проверить» в кабинете Echo AI, в блоке «Подтверждение прав на сайт».",
    "",
    "Отчет: что и куда добавлено, вывод проверки, что не получилось и почему.",
  ];
  if (method === "META_TAG" && i.META_TAG) {
    return [
      ...head("метатег"),
      `Добавь в блок <head> главной страницы ${site} строку:`,
      i.META_TAG.code,
      "",
      "Тег должен быть в HTML, который сайт отдает при открытии страницы. Если сайт на конструкторе, используй его настройку для своего кода в <head>.",
      "Нельзя: менять или удалять другие теги и содержимое страницы, удалять уже существующие теги yandex-verification.",
      "",
      "Проверка:",
      `  curl -s ${site}/ | grep yandex-verification    ожидается: строка с этим тегом`,
      ...tail,
    ].join("\n");
  }
  if (method === "HTML_FILE" && i.HTML_FILE) {
    return [
      ...head("HTML-файл"),
      `Создай в корне сайта файл ${i.HTML_FILE.file_name}, чтобы он открывался по адресу ${i.HTML_FILE.url} (ответ 200, без переадресации на другую страницу), с содержимым ровно:`,
      i.HTML_FILE.content,
      "",
      "Нельзя: менять или удалять другие файлы сайта.",
      "",
      "Проверка:",
      `  curl -s ${i.HTML_FILE.url}    ожидается: содержимое выше`,
      ...tail,
    ].join("\n");
  }
  if (method === "DNS" && i.DNS) {
    const host = hostOfUrl(site) ?? site;
    return [
      ...head("запись домена"),
      `Добавь в панели, где управляются записи домена ${host}, новую запись:`,
      `- Тип: ${i.DNS.record_type}`,
      `- Имя: ${host} (для самого домена панели обычно пишут @ или оставляют поле пустым)`,
      `- Значение: ${i.DNS.value}`,
      "- Время жизни (TTL): по умолчанию",
      "",
      "Нельзя: менять или удалять существующие записи, в том числе другие записи TXT (например SPF почты): нужна новая запись рядом с ними.",
      "",
      "Проверка (изменения доходят до суток):",
      `  dig +short TXT ${host} @1.1.1.1    ожидается: среди ответов "${i.DNS.value}"`,
      ...tail,
    ].join("\n");
  }
  return null;
}
