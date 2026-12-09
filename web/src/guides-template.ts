// Подстановка данных клиента в тексты инструкций (Issue #110). Тексты остаются данными (src/guides/*.md),
// здесь только небольшой разбор двух конструкций, без выполнения кода:
//   {{имя}} или {{имя|запасной текст}}  значение подставляется, нет значения: запасной текст (или имя не показывается)
//   [[если имя]] ... [[иначе]] ... [[/если]]  также [[если !имя]] и [[если имя=значение]] (без вложенности)
// В текст попадают только проверенные значения: домен (латиница, цифры, точки, дефисы), номер счетчика (цифры),
// движок из списка. Чужой текст и разметка подставиться не могут.
import type { Site } from "./api/types";

export interface GuideContext {
  /** Домен сайта без схемы и www, например company.ru. */
  domain?: string;
  /** Адрес сайта с https, без пути. */
  site_url?: string;
  /** Номер счетчика Метрики, о котором идет речь (найденный на сайте или выбранный клиентом). */
  counter_id?: string;
  /** Движок, только если он известен: wordpress, tilda, bitrix. */
  engine?: string;
  /** Производные: blog.<домен>, адрес сайта с отладкой Метрики, ссылка на счетчик в Метрике. */
  blog_host?: string;
  debug_url?: string;
  counter_url?: string;
}

export type GuideVar = keyof GuideContext;
export const GUIDE_VARS: GuideVar[] = ["domain", "site_url", "counter_id", "engine", "blog_host", "debug_url", "counter_url"];

const DOMAIN = /^(?=.{1,253}$)([a-z0-9-]{1,63}\.)+[a-z0-9-]{2,63}$/;
const COUNTER = /^[0-9]{1,16}$/;
const KNOWN_ENGINES = new Set(["wordpress", "tilda", "bitrix"]);

/** Домен из адреса сайта в нижнем регистре, без схемы, пути и www. Не похоже на домен: null. */
export function domainOf(url: string | null | undefined): string | null {
  const raw = (url ?? "").trim().toLowerCase();
  if (!raw) return null;
  const m = raw.match(/^(?:https?:\/\/)?([^/?#:\s]+)/);
  const host = (m?.[1] ?? "").replace(/^www\./, "").replace(/\.$/, "");
  return DOMAIN.test(host) ? host : null;
}

export function guideContext(site: Pick<Site, "url" | "engine"> | null, counter?: string | null): GuideContext {
  const ctx: GuideContext = {};
  const domain = domainOf(site?.url);
  if (domain) {
    ctx.domain = domain;
    ctx.site_url = `https://${domain}`;
    ctx.blog_host = `blog.${domain}`;
    ctx.debug_url = `https://${domain}/?_ym_debug=2`;
  }
  if (site && KNOWN_ENGINES.has(site.engine)) ctx.engine = site.engine;
  // Номер только из ссылки мастера (его нашла проба или он есть на аккаунте): сохраненный выбор клиента сюда не годится,
  // инструкция говорит «мы увидели», а не «вы выбрали».
  if (counter && COUNTER.test(counter)) {
    ctx.counter_id = counter;
    ctx.counter_url = `https://metrika.yandex.ru/dashboard?id=${counter}`;
  }
  return ctx;
}

const VAR = /\{\{\s*([a-z_]+)\s*(?:\|([^}]*))?\}\}/g;
const IF = /^\s*\[\[если\s+(!?)([a-z_]+)(?:=([a-z0-9_-]+))?\s*\]\]\s*$/;
const ELSE = /^\s*\[\[иначе\]\]\s*$/;
const END = /^\s*\[\[\/если\]\]\s*$/;

function has(ctx: GuideContext, name: string): boolean {
  return Object.prototype.hasOwnProperty.call(ctx, name) && Boolean(ctx[name as GuideVar]);
}

function blocksAreBalanced(body: string): boolean {
  let open = false;
  for (const line of body.split("\n")) {
    if (IF.test(line)) {
      if (open) return false;
      open = true;
    } else if (ELSE.test(line)) {
      if (!open) return false;
    } else if (END.test(line)) {
      if (!open) return false;
      open = false;
    }
  }
  return !open;
}

/** Подставляет данные и убирает неподходящие блоки. Незнакомое имя в {{ }} показывается запасным текстом или пусто. */
export function fillGuide(body: string, ctx: GuideContext): string {
  // Ошибка в разметке текста (блок не закрыт, вложенность, лишний конец) не должна прятать шаги инструкции:
  // тогда показываем весь текст без выбора блоков, служебные строки убираем.
  const safe = blocksAreBalanced(body);
  const out: string[] = [];
  let state: { on: boolean; inElse: boolean } | null = null;
  for (const line of body.split("\n")) {
    if (!safe && (IF.test(line) || ELSE.test(line) || END.test(line))) continue;
    const mIf = safe ? line.match(IF) : null;
    if (mIf) {
      const [, not, name, value] = mIf;
      const base = value !== undefined ? has(ctx, name) && ctx[name as GuideVar] === value : has(ctx, name);
      state = { on: not ? !base : base, inElse: false };
      continue;
    }
    if (safe && state && ELSE.test(line)) {
      state = { on: !state.on, inElse: true };
      continue;
    }
    if (safe && state && END.test(line)) {
      state = null;
      continue;
    }
    if (state && !state.on) continue;
    out.push(
      line.replace(VAR, (_all, name: string, fallback: string | undefined) =>
        has(ctx, name) ? String(ctx[name as GuideVar]) : (fallback ?? "").trim(),
      ),
    );
  }
  return out.join("\n");
}

/** Что подставлено, для строки «Подставлены данные вашего сайта». Только то, что реально есть. */
export function substituted(ctx: GuideContext): string[] {
  const parts: string[] = [];
  if (ctx.domain) parts.push(ctx.domain);
  if (ctx.counter_id) parts.push(`счетчик № ${ctx.counter_id}`);
  return parts;
}
