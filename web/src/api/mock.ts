// Демо-API: выдуманная компания «ВентПром» (ventprom.example). Не боевой код: в боевой сборке не попадает в бандл.
// Сценарий выбирается параметром ?mock=<имя> и хранится в sessionStorage:
//   fresh (по умолчанию) | connected | failing (Метрика не ответила) | empty (счетчиков и сайтов нет) | admin | member (не владелец)
//   | expired (доступ к Яндексу перестал работать: плашка «Подключить заново», Issue #111)
import {
  ApiRequestError,
  type Api,
  type ArticleDecision,
  type ArticleDetail,
  type Brief,
  type BriefData,
  type Connection,
  type DiscoverResponse,
  type Me,
  type Site,
  type SiteInput,
  type SiteProbe,
} from "./types";

export type MockScenario = "fresh" | "connected" | "failing" | "empty" | "admin" | "member" | "expired";
const SCENARIOS: MockScenario[] = ["fresh", "connected", "failing", "empty", "admin", "member", "expired"];
const KEY = "echo-mock-state-v1";
const delay = (ms = 220) => new Promise((r) => setTimeout(r, ms));

interface State {
  signedIn: boolean;
  probe: SiteProbe | null;
  scenario: MockScenario;
  connection: Connection;
  site: Site | null;
  brief: Brief;
  articles: ArticleDetail[];
}

const NOW = "2026-12-08T12:00:00Z";
const scopes = ["login:info", "metrika:read", "webmaster:hostinfo"];

function articles(): ArticleDetail[] {
  const mk = (id: string, slug: string, title: string, status: ArticleDetail["status"], publish_at: string | null, extra: Partial<ArticleDetail> = {}): ArticleDetail => ({
    id,
    slug,
    title,
    status,
    publish_at,
    updated_at: NOW,
    meta_description: "Как выбрать приточную вентиляцию для склада: расчет воздухообмена, шаблон таблицы и частые ошибки.",
    client_comment: null,
    blocks: [
      { type: "p", text: "Демо-текст статьи. Реальные факты в статьях берутся только из брифа клиента, цены только из файла цен." },
      { type: "h2", text: "Как посчитать воздухообмен" },
      { type: "p", text: "Объем помещения умножаем на кратность воздухообмена. Таблица кратностей приложена к статье как шаблон." },
      { type: "ul", text: ["Складские помещения без людей: 1–2 обмена в час", "Рабочие зоны: по нормам для вашего вида деятельности"] },
    ],
    ...extra,
  });
  return [
    mk("a1", "raschet-vozdukhoobmena-sklada", "Расчет воздухообмена склада: таблица и пример", "in_review", null),
    mk("a2", "kak-vybrat-pritochnuyu-ventilyaciyu", "Как выбрать приточную вентиляцию для цеха", "in_review", null),
    mk("a3", "shablon-tz-na-ventilyaciyu", "Шаблон технического задания на вентиляцию", "revision_requested", null, { client_comment: "Уточните единицы измерения в таблице." }),
    mk("a4", "kogda-menyat-filtry", "Когда менять фильтры вентиляции: график обслуживания", "scheduled", "2026-12-15T09:00:00Z"),
    mk("a5", "zvukoizolyaciya-ventilyatsii", "Шум вентиляции: как снизить без замены оборудования", "published", "2026-12-01T09:00:00Z"),
  ];
}

function initial(scenario: MockScenario): State {
  const connected = scenario === "connected" || scenario === "admin" || scenario === "member" || scenario === "expired";
  return {
    signedIn: false,
    probe: null,
    scenario,
    connection:
      scenario === "expired"
        ? { provider: "yandex", status: "action_required", scopes, updated_at: NOW, reason: "refresh_rejected", checked_at: NOW }
        : { provider: "yandex", status: "connected", scopes, updated_at: NOW },
    site: connected ? { url: "https://ventprom.example", engine: "wordpress", metrika_counter_id: "10000001", webmaster_host_id: "https:ventprom.example:443" } : null,
    brief: connected
      ? { data: { company: "ВентПром, вентиляция для складов и цехов", services: "Монтаж и обслуживание приточной вентиляции", regions: "Челябинск, Екатеринбург" }, updated_at: NOW }
      : { data: {}, updated_at: null },
    articles: articles(),
  };
}

function discoverFor(s: MockScenario): DiscoverResponse {
  if (s === "empty") return { metrika: { status: "none", items: [] }, webmaster: { status: "none", items: [] } };
  const hosts = [
    { id: "https:ventprom.example:443", url: "https://ventprom.example", verified: true },
    { id: "https:old-ventprom.example:443", url: "https://old-ventprom.example", verified: false },
  ];
  if (s === "failing") {
    return { metrika: { status: "error", error: "unavailable", items: [] }, webmaster: { status: "ok", items: hosts } };
  }
  return {
    metrika: {
      status: "ok",
      items: [
        { id: "10000001", name: "Сайт ВентПром", site: "ventprom.example" },
        { id: "10000002", name: "Старый сайт", site: "old-ventprom.example" },
      ],
    },
    webmaster: { status: "ok", items: hosts },
  };
}

/** Демо-проба по имени сайта: каждый домен показывает один из случаев мастера. Боевой сервер отвечает такой же формой. */
function probeFor(url: string): SiteProbe {
  const host = url.replace(/^https?:\/\//, "").replace(/^www\./, "").replace(/[/?#].*$/, "");
  const base = { url: `https://${host}`, checked_at: "2026-12-09T10:00:00Z", reason: null };
  const ok = (engine: SiteProbe["engine"], counters: SiteProbe["counters"]): SiteProbe => ({ ...base, status: "ok", engine, counters });
  if (host === "ventprom.example") return ok("wordpress", { status: "found", ids: ["10000001"] }); // счетчик есть и на аккаунте
  if (host === "foreign.example") return ok("wordpress", { status: "found", ids: ["77777777"] }); // счетчик чужого аккаунта
  if (host === "nocounter.example") return ok("tilda", { status: "not_in_html", ids: [] }); // на сайте счетчика нет
  if (host === "unknown.example") return ok("unknown", { status: "not_in_html", ids: [] }); // движок не определился
  if (host === "tagmanager.example") return ok("bitrix", { status: "not_determined", ids: [] }); // счетчик может быть в тег-менеджере
  return { ...base, status: "no_data", reason: "Сайт не отвечает или закрыт проверкой от ботов", engine: null, counters: { status: "no_data", ids: [] } };
}

export function createMockApi(storage: Storage = sessionStorage, search: string = location.search): Api {
  const params = new URLSearchParams(search);
  const asked = params.get("mock") as MockScenario | null;
  let state: State;
  try {
    state = JSON.parse(storage.getItem(KEY) ?? "null") as State;
  } catch {
    state = null as unknown as State;
  }
  if (!state || (asked && SCENARIOS.includes(asked) && asked !== state.scenario)) {
    state = initial(asked && SCENARIOS.includes(asked) ? asked : "fresh");
  }
  if (params.get("mock_login") === "1") {
    // Новый вход через Яндекс выдает права заново, но только если входили не мы в этой же сессии.
    // Сценарий expired показывает плашку и после входа (на сервере вход того же аккаунта подключение лечит).
    if (!state.signedIn && state.scenario !== "expired") state.connection = { provider: "yandex", status: "connected", scopes, updated_at: NOW };
    state.signedIn = true;
  }
  if (params.get("mock_login") === "0") state.signedIn = false;
  const save = () => storage.setItem(KEY, JSON.stringify(state));
  save();

  const need = () => {
    if (!state.signedIn) throw new ApiRequestError("unauthorized", 401);
  };

  return {
    startLogin: async () => `${location.origin}/?mock_login=1`,
    async me(): Promise<Me | null> {
      await delay(120);
      if (!state.signedIn) return null;
      return {
        user: { id: "u1", display_name: "Иван Петров", yandex_login: "ivan.petrov" },
        client: { id: "c1", name: "ВентПром", slug: "ventprom" },
        platform_role: state.scenario === "admin" ? "super_admin" : "client",
        membership_role: state.scenario === "member" ? "member" : "owner",
        connections: [state.connection],
        site: state.site,
      };
    },
    async logout() {
      await delay(80);
      state.signedIn = false;
      save();
    },
    async startConnect() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(100);
      // Демо: Яндекс «выдал» права сразу, возврат на кабинет с ?connected=1.
      state.connection = { provider: "yandex", status: "connected", scopes, updated_at: NOW };
      save();
      return `${location.origin}/?connected=1`;
    },
    async discover() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(500);
      return discoverFor(state.scenario);
    },
    async saveSite(input: SiteInput): Promise<Site> {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay();
      if (!/^https?:\/\/[^\s/]+\.[^\s/]+/.test(input.url)) throw new ApiRequestError("invalid_url", 422);
      state.site = { ...input };
      save();
      return state.site;
    },
    async probeSite(url: string) {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay(700);
      if (/ratelimited\.example/.test(url)) throw new ApiRequestError("rate_limited", 429);
      if (/broken\.example/.test(url)) throw new ApiRequestError("http_500", 500);
      state.probe = probeFor(url);
      save();
      return state.probe;
    },
    async getProbe() {
      need();
      await delay(100);
      return state.probe;
    },
    async revokeYandex() {
      need();
      if (state.scenario === "member") throw new ApiRequestError("owner_only", 403);
      await delay();
      state.connection = { provider: "yandex", status: "revoked", scopes: [], updated_at: NOW };
      save();
    },
    async getBrief() {
      need();
      await delay(150);
      return state.brief;
    },
    async saveBrief(patch: BriefData) {
      need();
      await delay(200);
      state.brief = { data: { ...state.brief.data, ...patch }, updated_at: new Date().toISOString() };
      save();
      return state.brief;
    },
    async listArticles() {
      need();
      await delay(200);
      return state.articles.map(({ blocks: _b, meta_description: _m, client_comment: _c, ...s }) => s);
    },
    async getArticle(id) {
      need();
      await delay(150);
      const a = state.articles.find((x) => x.id === id);
      if (!a) throw new ApiRequestError("not_found", 404);
      return a;
    },
    async decideArticle(id, d: ArticleDecision) {
      need();
      await delay();
      const a = state.articles.find((x) => x.id === id);
      if (!a) throw new ApiRequestError("not_found", 404);
      if (a.status !== "in_review") throw new ApiRequestError("not_in_review", 409);
      if (d.decision === "approve") a.status = "approved";
      else if (d.decision === "request_revision") {
        a.status = "revision_requested";
        a.client_comment = d.comment;
      } else {
        a.status = "rejected";
        a.client_comment = d.comment;
      }
      a.updated_at = new Date().toISOString();
      save();
      return a;
    },
  };
}
