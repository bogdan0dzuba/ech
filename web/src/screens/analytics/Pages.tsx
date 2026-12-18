import type { MetricPeriod } from "../../api/types";
import { EmptyState } from "../../ui/kit";
import { PublishedList } from "../Published";
import { SitePagesPanel } from "../SitePages";

/**
 * «Аналитика» → «Страницы и статьи» (решение 872): страницы сайта по Метрике за выбранный период, затем результаты
 * статей Echo AI после выхода. Режим поддержки видит страницы (числа Метрики, /api/site/pages в ALLOWED_GET), а
 * результаты статей нет: /api/published/results вне ALLOWED_GET, сервер ответил бы 403, поэтому не запрашиваем.
 */
export function Pages({ period, support }: { period: MetricPeriod; support: boolean }) {
  return (
    <div className="stack-lg">
      <SitePagesPanel period={period} />
      <section className="stack" aria-label="Статьи Echo AI после выхода">
        <h2 className="an-h">Статьи Echo AI: что стало после выхода</h2>
        {support ? <EmptyState title="В режиме поддержки не показываются">Эти данные видит только клиент.</EmptyState> : <PublishedList />}
      </section>
    </div>
  );
}
