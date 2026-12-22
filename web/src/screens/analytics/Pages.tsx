import { useCallback, useState } from "react";
import type { MetricPeriod } from "../../api/types";
import { EmptyState } from "../../ui/kit";
import { PERIOD_LABEL } from "../analyticsModel";
import { PageEditPanel, type EditRequest } from "../PageEdit";
import type { LinkBatchRequest } from "../PageLinkBatch";
import { PageWatchPanel } from "../PageWatch";
import { PublishedList } from "../Published";
import { SitePagesPanel } from "../SitePages";

/**
 * «Аналитика» → «Страницы и статьи» (решение 872): страницы сайта по Метрике за выбранный период, затем результаты
 * статей Echo AI после выхода. Режим поддержки видит страницы (числа Метрики, /api/site/pages в ALLOWED_GET), а
 * результаты статей нет: /api/published/results вне ALLOWED_GET, сервер ответил бы 403, поэтому не запрашиваем.
 */
export function Pages({ period, custom = false, week = false, support }: { period: MetricPeriod; custom?: boolean; week?: boolean; support: boolean }) {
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
      {!support && <PageWatchPanel onEdit={canEdit ? edit : undefined} onLinks={canEdit ? links : undefined} />}
      <PageEditPanel request={request} batch={batch} onReady={setCanEdit} />
      <SitePagesPanel period={period} />
      <section className="stack" aria-label="Статьи Echo AI после выхода">
        <h2 className="an-h">Статьи Echo AI: что стало после выхода</h2>
        {support ? <EmptyState title="В режиме поддержки не показываются">Эти данные видит только клиент.</EmptyState> : <PublishedList />}
      </section>
    </div>
  );
}
