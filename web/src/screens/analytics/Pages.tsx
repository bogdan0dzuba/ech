import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { useLocation } from "react-router-dom";
import type { MetricPeriod } from "../../api/types";
import { useSessionOptional, useTeam } from "../../auth/session";
import { EmptyState } from "../../ui/kit";
import { PERIOD_LABEL } from "../analyticsModel";
import { PageEditPanel, type EditRequest } from "../PageEdit";
import { PageMergePanel } from "../PageMerge";
import type { LinkBatchRequest } from "../PageLinkBatch";
import { PageWatchPanel } from "../PageWatch";
import { PublishedList } from "../Published";
import { SitePagesPanel } from "../SitePages";
import { PagesOutcome } from "./PagesOutcome";
import { PostResults } from "./PostResults";

/** Якорь инструментов команды: ссылка с ним открывает их сразу. */
const TOOLS = "team-tools";

/**
 * «Аналитика» → «Страницы и статьи» (решение 872): итог по страницам, страницы сайта по Метрике за выбранный период, затем результаты
 * статей Echo AI после выхода. Режим поддержки видит страницы (числа Метрики, /api/site/pages в ALLOWED_GET), а
 * результаты статей нет: /api/published/results вне ALLOWED_GET, сервер ответил бы 403, поэтому не запрашиваем.
 * Очередь работы и «Правка страниц» только у команды, свернуты внизу: клиенту нужен итог, а не наш список дел.
 */
export function Pages({ period, custom = false, week = false, support }: { period: MetricPeriod; custom?: boolean; week?: boolean; support: boolean }) {
  const team = useTeam();
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  // закрыли инструменты: итог выше читаем заново, работа могла его изменить
  const [closed, setClosed] = useState(0);
  // кнопки «Предложить текст» и «Подобрать место» в очереди открывают страницу в форме правки (Issue #1359), если правка включена
  const [canEdit, setCanEdit] = useState(false);
  const [request, setRequest] = useState<EditRequest | null>(null);
  const edit = useCallback((url: string, what: EditRequest["what"]) => setRequest((r) => ({ url, what, n: (r?.n ?? 0) + 1 })), []);
  const [batch, setBatch] = useState<LinkBatchRequest | null>(null);
  const links = useCallback((urls: string[]) => setBatch((b) => ({ urls, n: (b?.n ?? 0) + 1 })), []);
  return (
    <div className="stack-lg">
      {/* /api/site/pages считается за 28, 90 дней и с начала работы: за свои даты страниц нет, показан прежний период */}
      {custom && <p className="small" role="note">Страницы сайта за {week ? "7 дней" : "свои даты"} пока не считаются: показан период «{PERIOD_LABEL[period]}».</p>}
      {/* числа Google по страницам режиму поддержки не показываются (решение 110): маршрут ответил бы 403 */}
      {!support && !me?.view_only && <PagesOutcome key={closed} />}
      {me?.view_only && <p className="small muted" role="note">Страницы в поиске и что изменил Echo AI видит только тот, кто ведет сайт: там числа Google.</p>}
      <SitePagesPanel period={period} />
      <section className="stack" aria-label="Статьи Echo AI после выхода">
        <h2 className="an-h">Статьи Echo AI: что стало после выхода</h2>
        {support ? <EmptyState title="В режиме поддержки не показываются">Эти данные видит только клиент.</EmptyState> : <PublishedList />}
      </section>
      {!support && <PostResults />}
      {/* в режиме поддержки очереди нет: остается одна «Правка страниц», если сайт ее допускает */}
      {support ? <PageEditPanel request={request} batch={batch} onReady={setCanEdit} /> : team && (
        <TeamTools onClose={() => setClosed((n) => n + 1)}>
          <PageWatchPanel onEdit={canEdit ? edit : undefined} onLinks={canEdit ? links : undefined} />
          <PageEditPanel request={request} batch={batch} onReady={setCanEdit} />
          <PageMergePanel />
        </TeamTools>
      )}
    </div>
  );
}

/** Служебное: содержимое грузится при первом открытии и остается, чтобы недописанная правка не пропала. */
function TeamTools({ children, onClose }: { children: ReactNode; onClose: () => void }) {
  const asked = useLocation().hash === `#${TOOLS}`;
  const box = useRef<HTMLDetailsElement>(null);
  const [opened, setOpened] = useState(asked);
  const [open, setOpen] = useState(asked);
  // ссылка с якорем могла прийти и на уже открытую вкладку
  useEffect(() => { if (asked) { setOpened(true); setOpen(true); } }, [asked]);
  useEffect(() => { if (asked) box.current?.scrollIntoView?.({ block: "start" }); }, [asked]);
  return (
    <details id={TOOLS} ref={box} className="card" data-role="team-tools" open={open} onToggle={(e) => {
      const now = e.currentTarget.open;
      if (now === open) return;
      setOpen(now);
      if (now) setOpened(true);
      else onClose();
    }}>
      <summary><b>Инструменты команды</b> <span className="small muted">Очередь страниц и правки. Клиент этого не видит.</span></summary>
      {opened && <div className="stack-lg" style={{ marginTop: 16 }}>{children}</div>}
    </details>
  );
}
