import { createContext, useContext, type ReactNode } from "react";
import type { Api } from "./types";

const Ctx = createContext<Api | null>(null);

export function ApiProvider({ api, children }: { api: Api; children: ReactNode }) {
  return <Ctx.Provider value={api}>{children}</Ctx.Provider>;
}

export function useApi(): Api {
  const api = useContext(Ctx);
  if (!api) throw new Error("ApiProvider не подключен");
  return api;
}
