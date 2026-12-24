import { useCallback, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useMe } from "../auth/session";
import { isOwner } from "../roles";
import { useHashAnchor } from "../ui/useHashAnchor";
import type { ChannelState } from "./channelState";
import { SiteReport } from "./SiteReport";

/** Группа Telegram, куда раз в неделю приходит отчет по сайту (решение 1601): те же кнопки, что у отчета в списке сайтов. */
export function ReportGroup({ onState }: { onState?: (s: ChannelState) => void }) {
  const me = useMe();
  const navigate = useNavigate();
  const root = useRef<HTMLElement>(null);
  const [ready, setReady] = useState(false);
  useHashAnchor("#report-group", root, ready);
  const tell = useCallback((s: ChannelState) => {
    setReady(s.status !== "loading");
    onState?.(s);
  }, [onState]);
  if (!reportGroupShown(me)) return null;
  return (
    <section className="card stack tg-card" id="report-group" ref={root} aria-labelledby="rg-h">
      <div className="panel-title"><h2 id="rg-h">Группа Telegram для отчета</h2></div>
      <p className="muted">Раз в неделю бот присылает в группу отчет по этому сайту. Группа для каждого сайта своя.</p>
      <SiteReport projectId={me.client.id} host={me.site!.url} owner groupsOnly onSetup={() => navigate("/notifications")} onState={tell} />
    </section>
  );
}

/** Подключает только владелец сайта, в режиме поддержки сервер откажет. */
export const reportGroupShown = (me: ReturnType<typeof useMe>) => isOwner(me) && !me.support && Boolean(me.site);
