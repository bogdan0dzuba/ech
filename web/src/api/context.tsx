import { createContext, useContext, useMemo, type ReactNode } from "react";
import type { Api } from "./types";

const Ctx = createContext<Api | null>(null);

export function ApiProvider({ api, children }: { api: Api; children: ReactNode }) {
  return <Ctx.Provider value={api}>{children}</Ctx.Provider>;
}

/**
 * API экранов одного кабинета (Issue #1269). Экран делает несколько запросов подряд, а сайт вкладки за это время могут
 * сменить: следующий запрос прежнего экрана не отправляется, иначе он ушел бы в новый сайт. Сами экраны при смене кабинета монтируются заново (Layout).
 */
export function ScreenApi({ client, support, children }: { client: string | undefined; support: boolean; children: ReactNode }) {
  const api = useApi();
  const own = useMemo(() => (client && api.forScreen ? api.forScreen({ client, support }) : api), [api, client, support]);
  return <Ctx.Provider value={own}>{children}</Ctx.Provider>;
}

export function useApi(): Api {
  const api = useContext(Ctx);
  if (!api) throw new Error("ApiProvider не подключен");
  return api;
}
