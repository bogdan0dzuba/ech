import { useCallback, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useMe } from "../auth/session";
import { isOwner } from "../roles";
import { Badge } from "../ui/kit";
import { useHashAnchor } from "../ui/useHashAnchor";
import type { ChannelState } from "./channelState";
import { SiteReport } from "./SiteReport";

/** Группа Telegram, куда приходят отчеты по сайту (решение 1601): те же кнопки, что у отчета в списке сайтов. */
export function ReportGroup({ onState }: { onState?: (s: ChannelState) => void }) {
  const me = useMe();
  const navigate = useNavigate();
  const root = useRef<HTMLElement>(null);
  const [{ status, name }, setState] = useState<ChannelState>({ status: "loading", hidden: false, name: null });
  useHashAnchor("#report-group", root, status !== "loading");
  const tell = useCallback((s: ChannelState) => {
    setState(s);
    onState?.(s);
  }, [onState]);
  if (!reportGroupShown(me)) return null;
  return (
    <section className="card stack tg-card" id="report-group" ref={root} aria-labelledby="rg-h">
      <div className="panel-title">
        <h2 id="rg-h">Группа Telegram для отчета</h2>
        {status !== "loading" && status !== "failed" && <Badge tone={status === "active" ? "ok" : status === "needs_action" ? "warn" : undefined}>
          {status === "active" ? "Подключена" : status === "needs_action" ? "Нужно действие" : name ? "Отчеты выключены" : "Не подключена"}
        </Badge>}
      </div>
      <p className="muted">Бот сам присылает в группу отчеты по этому сайту: за неделю и за месяц. Группа для каждого сайта своя.</p>
      <SiteReport projectId={me.client.id} host={me.site!.url} owner groupsOnly onSetup={() => navigate("/notifications")} onState={tell} />
    </section>
  );
}

/** Подключает только владелец сайта, в режиме поддержки сервер откажет. */
export const reportGroupShown = (me: ReturnType<typeof useMe>) => isOwner(me) && !me.support && Boolean(me.site);
