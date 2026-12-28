// Инструкция «добавьте записи домена» для человека и текст-задание для ИИ-ассистента или помощника (кнопка «Скопировать задание»).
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
 * лежит в зоне example.ru). Без зоны из пробы угадываем только домен из двух частей (lida-ai.ru): у сайта на поддомене
 * (shop.example.ru) или на домене вроде example.com.ru граница зоны неизвестна, и короткое имя было бы неверным.
 * Зоны нет: показываем только полное имя.
 */
export function zoneFor(host: string | null, providerZone: string | null, siteUrl: string | null): string | null {
  if (!host) return null;
  const h = clean(host);
  const site = domainOf(siteUrl);
  const guess = site && site.split(".").length === 2 ? site : null;
  for (const z of [providerZone, guess]) {
    if (!z) continue;
    const zone = clean(z);
    if (zone && (h === zone || h.endsWith(`.${zone}`))) return zone;
  }
  return null;
}

/** Что человек ввел в поле «Адрес блога». ok: имя для сервера (адрес очищен от схемы, www и косой черты); path и root: подсказка у поля. */
export type HostInput =
  | { kind: "empty" }
  | { kind: "ok"; host: string }
  | { kind: "path"; typed: string; suggestion: string }
  | { kind: "root"; suggestion: string };

const LABEL = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;

/**
 * Разбор ввода имени поддомена (Issue #669, случай владельца: в поле вставлен адрес https://lida-ai.ru/blog/). Сервер
 * (blog.normalize_host) адрес не принимает, поэтому кабинет сам убирает схему, www, порт и косую черту в конце, а адрес
 * с путем или сам адрес сайта не отправляет и предлагает подходящее имя. Проверку имени по правилам делает сервер.
 */
export function parseHostInput(raw: string, siteDomain: string | null): HostInput {
  let v = raw.trim().toLowerCase();
  if (!v) return { kind: "empty" };
  v = v.replace(/^[a-z][a-z0-9+.-]*:\/\//, "");
  const cut = v.search(/[/?#]/);
  let host = cut < 0 ? v : v.slice(0, cut);
  const rest = cut < 0 ? "" : v.slice(cut);
  host = host.replace(/:\d+$/, "").replace(/\.+$/, "").replace(/^www\./, "");
  const segs = rest.split(/[?#]/)[0].split("/").filter(Boolean);
  const domain = siteDomain ? clean(siteDomain) : null;
  const isRoot = Boolean(domain) && host === domain;
  if (segs.length > 0 && host) {
    const seg = LABEL.test(segs[0]) ? segs[0] : "blog";
    // Предлагаем сам хост, только если он поддомен сайта: иначе (сайт, чужой домен) сервер откажет host_not_subdomain.
    const own = domain ? host.endsWith(`.${domain}`) : host.includes(".");
    const suggestion = own ? host : `${seg}.${domain ?? host}`;
    return { kind: "path", typed: `${host}/${segs.join("/")}`, suggestion };
  }
  if (isRoot) return { kind: "root", suggestion: `blog.${domain}` };
  return host ? { kind: "ok", host } : { kind: "empty" };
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

/** Запись клиента на месте, а наше имя не готово: чинить нам (blog_dns.TEAM_PROBLEMS). Бывают только при нашей записи CNAME. */
const TEAM_PROBLEMS = new Set<string>(["cname_target_missing", "cname_target_wrong", "target_caa_blocks"]);

/**
 * Владение доменом подтверждено, но адрес блога не откроется: последняя проверка нашла помеху (раунд 9, №1206).
 * client: исправить может клиент; team: только мы; null: помехи нет. То же правило, что publish_connection._blog_problem.
 */
export function blogBlockedByDns(v: { state: BlogView["state"]; dns?: BlogView["dns"] }): "client" | "team" | null {
  if (v.state !== "ready" || v.dns?.status !== "problem") return null;
  const found = v.dns.problems;
  return found.length > 0 && found.every((p) => TEAM_PROBLEMS.has(p)) ? "team" : "client";
}

/** Одни слова о помехе у подтвержденного блога: шаг мастера, строка «Блог», статус подключения. */
export const BLOG_BLOCKED_NOTE = {
  client: "Домен подтвержден, но блог пока не откроется: что мешает, видно в карточке блога",
  team: "Домен подтвержден, но блог пока не откроется: адрес не готов с нашей стороны, записи домена менять не нужно",
} as const;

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
  const ourSide = view.dns.problems.some((x) => TEAM_PROBLEMS.has(x));
  if (!checked) return verifiedHere ? "found" : "unchecked";
  if (view.dns.status === null) return verifiedHere ? "found" : "no_data";
  if (key === "cname") {
    if (p.has("cname_present")) return "wrong";
    if (ourSide) return "found";
    if (p.has("a_missing")) return "missing";
    if (p.has("a_wrong") || p.has("aaaa_present")) return "conflict";
    return own.verified && own.method === "cname" ? "found" : "missing";
  }
  if (p.has("a_missing")) return "missing";
  if (p.has("a_wrong")) return "wrong";
  if (p.has("aaaa_present") || p.has("cname_present")) return "conflict";
  return "found";
}

/** Прокси Cloudflare подменяет адрес имени: проверка видит чужой адрес и запись AAAA, которых в панели нет. */
export const CLOUDFLARE_HINT = "Домен в Cloudflare? Выключите прокси: облако серое.";

/**
 * Что делать с этой строкой, простыми словами. Технические названия только в скобках «для специалиста».
 * proxyMaybe: провайдер не определен или это Cloudflare, тогда к «ведет не на наш сервер» и «мешает другая запись»
 * добавляется подсказка про прокси (у известного другого провайдера ее нет).
 * overdue: запись не появилась за два дня, про «доходят до суток» уже не говорим.
 */
export function rowHint(state: RowState, rec: GuideRecord, zone: string | null, problems: string[], proxyMaybe = false, overdue = false): string | null {
  const proxy = proxyMaybe && rec.key !== "txt" ? ` ${CLOUDFLARE_HINT}` : "";
  switch (state) {
    case "missing":
      if (rec.key === "txt") return `Пока не видна или значение другое. ${overdue ? "Значение" : "Записи доходят до суток; значение"} вставляйте целиком.`;
      return zone && rec.short && rec.short !== "@"
        ? `Пока не видна${overdue ? "" : ", записи доходят до суток"}. Проверьте имя: «${rec.short}», без повтора домена (не ${rec.full}.${zone}).`
        : overdue ? "Пока не видна." : "Пока не видна, записи доходят до суток. Проверьте позже.";
    case "wrong":
      return (rec.key === "cname" ? "Ведет на другой адрес. Поставьте значение из поля «Значение»." : "Ведет не на наш сервер. Оставьте одно значение из поля «Значение».") + proxy;
    case "conflict":
      return (
        (problems.includes("aaaa_present")
          ? "У этого имени есть лишняя запись: удалите ее или напишите нам (для специалиста: запись AAAA)."
          : "У этого имени есть другая запись: удалите ее, нужна только эта (для специалиста: запись CNAME или лишний адрес).") + proxy
      );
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
    "- менять записи CAA. Если у домена они есть, они должны разрешать letsencrypt.org, и среди них не должно быть записи с незнакомым тегом и флагом 128; если это не так, сообщи владельцу домена.",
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
    const zone = zoneFor(host, null, `https://${host}`);
    const short = shortName(host, zone);
    const name =
      short === "@"
        ? `@ (это сам домен ${host}; в некоторых панелях для этого поле имени оставляют пустым)`
        : short
          ? `${short} (если панель просит полное имя: ${host})`
          : host;
    return [
      ...head("запись домена"),
      `Добавь в панели, где управляются записи домена ${host}, новую запись:`,
      `- Тип: ${i.DNS.record_type}`,
      `- Имя: ${name}`,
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
