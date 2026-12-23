import { useNavigate } from "react-router-dom";
import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import type { Insights, MetricDaySource, MetricPeriod, MetricPeriods } from "../../api/types";
import { useSiteOff } from "../../auth/session";
import { deltaView } from "../../change";
import { periodReason, rangeText } from "../../home";
import { KpiRow, KpiTile } from "../../ui/KpiTile";
import { BlockError, useBlock, type Block } from "./block";
import { SumTile } from "./Summary";

interface SiteTileDef {
  id: string;
  source: MetricDaySource;
  key: string;
  label: string;
  google?: boolean;
}

/** Весь сайт: те же источники и ключи, что у плиток «Аналитики» (числа совпадают); здесь только итог периода и изменение, без графиков. */
const SITE_TILES: SiteTileDef[] = [
  { id: "ya_clicks", source: "search", key: "clicks", label: "Переходы из Яндекса" },
  { id: "g_clicks", source: "google_search", key: "clicks", label: "Переходы из Google", google: true },
  { id: "visits", source: "goals", key: "visits_no_robots", label: "Визиты на сайт" },
  { id: "leads", source: "goals", key: "leads", label: "Заявки" },
];

const FOOT: Record<string, string> = {
  ya_clicks: "Вебмастер",
  g_clicks: "Search Console",
  visits: "Метрика, все источники, без роботов",
  leads: "Метрика, цели-заявки",
};

/**
 * «Весь сайт»: улучшаются ли показатели бизнеса. Плитка ведет в «Аналитику» (подробности там, Главная не повторяет ее
 * график и таблицы, решение 134). Изменение красится по правилам блока выводов (change.ts): колебание серое.
 */
export function SiteNow({ period, google, insights }: { period: MetricPeriod; google: boolean; insights: Block<Insights> & { retry: () => void } }) {
  const api = useApi();
  const nav = useNavigate();
  const search = useBlock(() => api.getMetricPeriods("search", period), [api, period]);
  const gsearch = useBlock(() => api.getMetricPeriods("google_search", period), [api, period], google);
  const goals = useBlock(() => api.getMetricPeriods("goals", period), [api, period]);
  const by: Partial<Record<MetricDaySource, Block<MetricPeriods> & { retry: () => void }>> = { search, google_search: gsearch, goals };
  const tiles = SITE_TILES.filter((t) => !t.google || google);
  return (
    <div className="stack">
      <KpiRow label="Весь сайт">
        {tiles.map((t) => {
          const b = by[t.source]!;
          const data = b.status === "ready" ? b.data : b.status === "loading" ? b.data : undefined;
          if (b.status === "error") {
            return (
              <div key={t.id} className="kpi" data-tile={`site_${t.id}`}>
                <span className="kpi-label">{t.label}</span>
                <BlockError onRetry={b.retry} />
              </div>
            );
          }
          if (!data) return <KpiTile key={t.id} label={t.label} value="" busy data={{ tile: `site_${t.id}` }} />;
          if (data.status !== "ok" || !data.current) {
            const why = periodReason(data);
            return <SumTile key={t.id} t={{ id: `site_${t.id}`, label: t.label, value: null, foot: FOOT[t.id], why: { text: why.text, link: why.link ?? undefined, linkText: "Подключения" } }} />;
          }
          const cur = data.current.values[t.key];
          const prev = data.previous?.values[t.key];
          const known = typeof cur === "number" && Number.isFinite(cur);
          if (!known && t.key === "leads") {
            // заявок нет в ответе при «ok»: цели-заявки не отмечены или набор целей сменился (решение 138); не ноль
            return <SumTile key={t.id} t={{ id: `site_${t.id}`, label: t.label, value: null, foot: FOOT[t.id], why: { text: "Нет данных: цели-заявки не отмечены или изменились", link: "/settings#lead-goals", linkText: "Цели" } }} />;
          }
          const range = rangeText(data.current.from, data.current.to);
          // «с начала работы» и сравнение без контроля подписываются так же, как в «Аналитике» (решения 148 и 864 п. 2)
          return (
            <KpiTile
              key={t.id}
              label={t.label}
              value={known ? (cur as number).toLocaleString("ru-RU", { maximumFractionDigits: 1 }) : "нет данных"}
              delta={known ? deltaView({ key: t.key, kind: "int", prev, cur }) : null}
              foot={`${FOOT[t.id]}, ${period === "start" ? "в среднем за месяц, к исходной точке, без контрольного сравнения" : data.no_control ? `${range}, без контрольного сравнения` : range}`}
              onSelect={() => nav("/analytics")}
              busy={b.status === "loading"}
              data={{ tile: `site_${t.id}`, source: t.source }}
            />
          );
        })}
      </KpiRow>
      <Changes q={insights} />
    </div>
  );
}

const notable = (c: Insights["changes"][number]) => c.trend === "up" || c.trend === "down";

/**
 * Коротко «что изменилось» по правилам блока выводов (docs/WHAT-CHANGED.md, решение 871): до двух заметных изменений и
 * один пункт «Проверить»; одинаковые «без заметных изменений» не повторяются, причин без данных нет. Пункты «нужно от
 * вас» уходят в общий блок «Нужно от вас» вверху Главной.
 */
function Changes({ q }: { q: Block<Insights> & { retry: () => void } }) {
  const off = useSiteOff();
  if (q.status === "off" || q.status === "error") return null; // блок выводов дополняет плитки: без него экран полон
  const body = q.status === "ready" ? q.data : q.status === "loading" ? q.data : undefined;
  if (!body) return null;
  const lines = body.changes.filter(notable).slice(0, 2);
  const checks = off ? [] : body.actions.filter((a) => a.kind === "check").slice(0, 1);
  const calm = lines.length === 0 && body.changes.length > 0;
  if (!lines.length && !checks.length && !calm) return null;
  return (
    <div className="hm-changes" data-testid="home-changes">
      <ul>
        {lines.map((c) => (
          <li key={`${c.source}:${c.metric}`} className={c.trend === "up" ? "wc-up" : "wc-down"}>
            <span aria-hidden="true">{c.trend === "up" ? "↑ " : "↓ "}</span>
            {c.text}
          </li>
        ))}
        {calm && <li className="muted">Заметных изменений нет: числа в пределах обычных колебаний.</li>}
        {checks.map((a) => (
          <li key={a.code}>
            Проверить: {a.text}
            {a.link ? (
              <>
                {" "}
                <Link to={a.link}>{a.link_text ?? "Открыть"}</Link>
              </>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}
