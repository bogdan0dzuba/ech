import { useEffect } from "react";
import type { ProposalGuard } from "./Proposal";

/** Переход по любой ссылке кабинета (меню, разделы) в этой же вкладке: сначала спрашивает guard. */
export function useLeaveGuard(guard: ProposalGuard) {
  useEffect(() => {
    const ask = (e: MouseEvent) => {
      if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      const link = (e.target as Element | null)?.closest?.("a[href]") as HTMLAnchorElement | null;
      if (!link || (link.target && link.target !== "_self") || link.origin !== window.location.origin) return;
      if (link.pathname === window.location.pathname && link.search === window.location.search && link.hash) return;
      if (guard.current?.() !== false) return;
      e.preventDefault();
      e.stopPropagation();
    };
    document.addEventListener("click", ask, true);
    return () => document.removeEventListener("click", ask, true);
  }, [guard]);
}
