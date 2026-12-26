// Где человек был в кабинете сайта и в управлении (Issue #1671): «В кабинет» и «В управление» возвращают туда же.
// Только в памяти вкладки: после перезагрузки открываются «Обзор» и начало управления.
import { useLayoutEffect } from "react";
import { useLocation } from "react-router-dom";
import type { Me } from "../api/types";
import { sectionFor } from "./siteNext";

const last = { user: "", client: "", site: "", manage: "" };

/** Запомнить открытый экран. `null`: ни кабинет, ни управление (справка, клиент, поддержка). */
export function useLastPlace(me: Me, where: "site" | "manage" | null): void {
  const { pathname, search } = useLocation();
  const user = me.user.id, client = me.client?.id ?? "";
  useLayoutEffect(() => {
    if (!where) return;
    if (last.user !== user) Object.assign(last, { user, client: "", site: "", manage: "" });
    // форма добавления открывается один раз: возвращаемся к списку, а не к ней
    const params = new URLSearchParams(search);
    params.delete("add");
    const path = pathname + (params.size ? `?${params}` : "");
    if (where === "manage") last.manage = path;
    else if (pathname === "/overview" || sectionFor(pathname, "")) Object.assign(last, { client, site: path });
  }, [where, user, client, pathname, search]);
}

export const siteBack = (me: Me): string => (last.user === me.user.id && last.client === me.client.id && last.site) || "/overview";
export const manageBack = (me: Me, home: string): string => (last.user === me.user.id && last.manage) || home;
