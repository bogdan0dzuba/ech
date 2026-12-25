import { useState } from "react";
import { useNavigate } from "react-router-dom";
import type { Project } from "../api/types";
import { siteOverviewPath, useMe, useSession } from "../auth/session";
import { projectErrorText } from "../errors";
import { useTrackMoves, watchMoves } from "./lastMove";

/** Под строкой сайта раскрыто одно: отчет, подключения, тариф или метка с архивом (только в «Клиентах»). */
export type RowPanel = "report" | "links" | "plan" | "marks";
export interface OpenPanel { id: string; what: RowPanel }

/** Общее поведение строк сайтов («Мои сайты» и «Клиенты»): что раскрыто под строкой и переход в кабинет сайта. */
export function useSiteRows() {
  const me = useMe();
  const { switchProject } = useSession();
  const navigate = useNavigate();
  const [open, setOpen] = useState<OpenPanel | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useTrackMoves();
  const opened = (id: string, what: RowPanel) => open?.id === id && open.what === what;
  // Раскрытый блок это новое действие: еще идущее переключение сайта отменяется, иначе оно закрыло бы его и увело на обзор
  const toggle = (id: string, what: RowPanel) => {
    setOpen(opened(id, what) ? null : { id, what });
    if (!opened(id, what)) void switchProject(me.client.id).catch((e) => setError(projectErrorText(e)));
  };

  /** Сделать сайт текущим и открыть `to` (без него обзор) или выполнить `then`. Сайт коллеги открывается только на просмотр. */
  async function choose(project: Pick<Project, "id" | "role">, to = siteOverviewPath(me), then?: () => void) {
    if (project.role === "team_viewer") {
      navigate(`/sites?team=${encodeURIComponent(project.id)}`);
      return;
    }
    if (busy) return;
    setBusy(true);
    setError(null);
    const movedTo = watchMoves();
    try {
      if (!(await switchProject(project.id))) return;
      const moved = movedTo();
      if (moved) {
        // Человек уже ушел со списка сам: поздний ответ его не уводит (№1206)
        if (moved.to !== moved.path) navigate(moved.to, { replace: true });
        return;
      }
      if (then) then();
      else navigate(to);
    } catch (e) {
      setError(projectErrorText(e));
    } finally {
      setBusy(false);
    }
  }
  return { open, opened, toggle, close: () => setOpen(null), choose, busy, setBusy, error, setError };
}
export type SiteRows = ReturnType<typeof useSiteRows>;
