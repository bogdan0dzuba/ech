import {
  ApiRequestError,
  type Api,
  type ArticleDecision,
  type ArticleDetail,
  type ArticleSummary,
  type Brief,
  type BriefData,
  type DiscoverResponse,
  type Me,
  type Site,
  type SiteInput,
  type SiteProbe,
} from "./types";
import { emitUnauthorized } from "./events";

/** Переходим только на https-адрес Яндекса: ответ сервера не должен уводить клиента на чужой сайт. */
export function isYandexUrl(u: string): boolean {
  try {
    const x = new URL(u);
    return x.protocol === "https:" && /(^|\.)(yandex\.(ru|com)|ya\.ru)$/.test(x.hostname);
  } catch {
    return false;
  }
}

/** Приводит ответ /api/me к типу Me: принимает форму PR 82 (роли сверху) и PR 77 (роли внутри user и client). */
export function normalizeMe(raw: unknown): Me {
  const r = raw as Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
  // Нет клиента: пространство не создано, выдумывать пустого клиента нельзя.
  if (!r || typeof r.client !== "object" || r.client === null) throw new ApiRequestError("no_client", 403);
  const { platform_role: userRole, ...user } = (r.user ?? {}) as Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
  const { role: clientRole, ...client } = (r.client ?? {}) as Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
  return {
    user: user as Me["user"],
    client: client as Me["client"],
    platform_role: (r.platform_role ?? userRole ?? "client") as Me["platform_role"],
    // Нет данных о роли = не владелец: лишних кнопок не показываем, решает все равно сервер.
    membership_role: (r.membership_role ?? clientRole ?? "member") as Me["membership_role"],
    connections: Array.isArray(r.connections) ? (r.connections as Me["connections"]) : [],
    site: (r.site ?? null) as Me["site"],
  };
}

export const DEFAULT_API_ORIGIN = "https://api.echo-ai.tech";

/** Боевой клиент: запросы с cookie echo_session (credentials: include), без токенов в коде. */
export function createHttpApi(origin: string = DEFAULT_API_ORIGIN, fetchFn: typeof fetch = (...a) => fetch(...a)): Api {
  async function call<T>(method: string, path: string, body?: unknown, opts: { allow401?: boolean } = {}): Promise<T | null> {
    let res: Response;
    try {
      res = await fetchFn(`${origin}${path}`, {
        method,
        credentials: "include",
        headers: body === undefined ? { Accept: "application/json" } : { Accept: "application/json", "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch {
      throw new ApiRequestError("network", 0);
    }
    if (res.status === 401 && opts.allow401) return null;
    if (res.status === 401) emitUnauthorized();
    if (!res.ok) {
      let code = `http_${res.status}`;
      try {
        const j = (await res.json()) as { error?: unknown };
        if (typeof j.error === "string") code = j.error;
      } catch {
        /* тело не JSON: остается код по статусу */
      }
      throw new ApiRequestError(code, res.status);
    }
    if (res.status === 204) return null;
    return (await res.json()) as T;
  }
  const must = async <T>(method: string, path: string, body?: unknown) => (await call<T>(method, path, body)) as T;

  return {
    startLogin: async () => {
      const r = await must<{ url?: unknown }>("POST", "/auth/yandex/start", { consent: true });
      if (typeof r.url !== "string" || !isYandexUrl(r.url)) throw new ApiRequestError("bad_login_url", 502);
      return r.url;
    },
    me: async () => {
      const raw = await call<unknown>("GET", "/api/me", undefined, { allow401: true });
      return raw ? normalizeMe(raw) : null;
    },
    logout: async () => {
      await call("POST", "/auth/logout");
    },
    startConnect: async () => {
      const r = await must<{ url?: unknown }>("POST", "/api/connections/yandex/start");
      if (typeof r.url !== "string" || !isYandexUrl(r.url)) throw new ApiRequestError("bad_login_url", 502);
      return r.url;
    },
    discover: () => must<DiscoverResponse>("POST", "/api/connections/yandex/discover"),
    saveSite: (input: SiteInput) => must<Site>("PUT", "/api/site", input),
    probeSite: (url: string) => must<SiteProbe>("POST", "/api/site/probe", { url }),
    getProbe: () => call<SiteProbe>("GET", "/api/site/probe"),
    revokeYandex: async () => {
      await call("DELETE", "/api/connections/yandex");
    },
    getBrief: () => must<Brief>("GET", "/api/brief"),
    saveBrief: (patch: BriefData) => must<Brief>("PUT", "/api/brief", { data: patch }),
    listArticles: () => must<ArticleSummary[]>("GET", "/api/articles"),
    getArticle: (id: string) => must<ArticleDetail>("GET", `/api/articles/${encodeURIComponent(id)}`),
    decideArticle: (id: string, d: ArticleDecision) => must<ArticleDetail>("POST", `/api/articles/${encodeURIComponent(id)}/decision`, d),
  };
}
