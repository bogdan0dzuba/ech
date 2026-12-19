import type { MetricPeriod } from "../../api/types";
import { EmptyState } from "../../ui/kit";
import { PERIOD_LABEL } from "../analytics";
import { PublishedList } from "../Published";
import { SitePagesPanel } from "../SitePages";

/**
 * «Аналитика» → «Страницы и статьи» (решение 872): страницы сайта по Метрике за выбранный период, затем результаты
 * статей Echo AI после выхода. Режим поддержки видит страницы (числа Метрики, /api/site/pages в ALLOWED_GET), а
 * результаты статей нет: /api/published/results вне ALLOWED_GET, сервер ответил бы 403, поэтому не запрашиваем.
 */
export function Pages({ period, custom = false, week = false, support }: { period: MetricPeriod; custom?: boolean; week?: boolean; support: boolean }) {
  return (
    <div className="stack-lg">
      {/* /api/site/pages считается за 28, 90 дней и с начала работы: за свои даты страниц нет, показан прежний период */}
      {week ? <p className="small" role="note">Страницы сайта за 7 дней пока не считаются.</p> : custom && <p className="small" role="note">Страницы сайта за свои даты пока не считаются: показан период «{PERIOD_LABEL[period]}».</p>}
      {!week && <SitePagesPanel period={period} />}
      <section className="stack" aria-label="Статьи Echo AI после выхода">
        <h2 className="an-h">Статьи Echo AI: что стало после выхода</h2>
        {support ? <EmptyState title="В режиме поддержки не показываются">Эти данные видит только клиент.</EmptyState> : <PublishedList />}
      </section>
    </div>
  );
}
