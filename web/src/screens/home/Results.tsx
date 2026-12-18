import { useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import type { MetricDaySource, MetricPeriod, MetricPeriods } from "../../api/types";
import { PERIOD_LABEL, TILES, tileView, type TileDef } from "../../home";
import { Skeleton } from "../../ui/kit";
import { BlockError, useBlock, type Block } from "./block";
import SearchChart from "./SearchChart";

const PERIODS: MetricPeriod[] = ["28", "90", "start"];

/**
 * «Результаты продвижения»: числа всего сайта за 28 дней, 90 дней или с начала работы. Три источника грузятся отдельно:
 * сбой одного оставляет числа двух других. Google без настройки на сервере не показывается совсем.
 * Переключатель «Весь сайт / Статьи Echo AI» появится, когда будет влит API вклада статей (PR 717, B14.8): до этого
 * показываем только весь сайт и прямо так и подписываем.
 */
export default function Results({ google, site }: { google: boolean; site: boolean }) {
  // Без сайта чисел нет ни у одного источника: одна строка вместо шести одинаковых причин и пустого графика.
  if (!site) {
    return (
      <section className="card stack" aria-labelledby="res-h" data-block="results">
        <h2 id="res-h" style={{ fontSize: 16 }}>Результаты продвижения</h2>
        <p className="small muted" data-testid="results-no-site">
          Числа появятся после подключения сайта: показы, переходы, визиты и заявки считаются по вашему сайту. <Link to="/connect?step=site">Указать сайт</Link>
        </p>
      </section>
    );
  }
  return <ResultsBody google={google} />;
}

function ResultsBody({ google }: { google: boolean }) {
  const api = useApi();
  const [period, setPeriod] = useState<MetricPeriod>("28");
  const search = useBlock(() => api.getMetricPeriods("search", period), [api, period]);
  const gsearch = useBlock(() => api.getMetricPeriods("google_search", period), [api, period], google);
  const goals = useBlock(() => api.getMetricPeriods("goals", period), [api, period]);
  const bySource: Record<MetricDaySource, (Block<MetricPeriods> & { retry: () => void }) | null> = {
    search,
    google_search: gsearch,
    goals,
    google_genai: null,
    google_traffic: null,
  };
  const tiles = TILES.filter((t) => !t.google || google);
  return (
    <section className="card stack" aria-labelledby="res-h" data-block="results">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="res-h">Результаты продвижения</h2>
        <div className="seg" role="group" aria-label="Период">
          {PERIODS.map((p) => (
            <button key={p} type="button" aria-pressed={period === p} onClick={() => setPeriod(p)}>
              {PERIOD_LABEL[p]}
            </button>
          ))}
        </div>
      </div>
      <p className="small muted">Весь сайт: весь поиск сайта, включая бренд и старые страницы, а не только наши статьи.</p>
      {period === "start" && (
        <p className="small" data-testid="start-note">
          С начала работы: в среднем за месяц, к исходному срезу до начала работы, без контрольного сравнения. Это наблюдение, а не вывод о том, что изменилось из-за статей.
        </p>
      )}
      <div className="home-tiles">
        {tiles.map((t) => (
          <Tile key={t.id} def={t} block={bySource[t.source]!} />
        ))}
      </div>
      <SearchChart google={google} period={period} search={search} gsearch={gsearch} />
    </section>
  );
}

function Tile({ def, block }: { def: TileDef; block: Block<MetricPeriods> & { retry: () => void } }) {
  const data = block.status === "ready" ? block.data : block.status === "loading" ? block.data : undefined;
  const busy = block.status === "loading";
  return (
    <div className={`home-tile${busy && data ? " home-stale" : ""}`} data-tile={def.id} aria-busy={busy || undefined}>
      <div className="small" style={{ fontWeight: 500 }}>
        {def.label}
        {def.sub && <div className="small muted" style={{ fontWeight: 400 }}>{def.sub}</div>}
      </div>
      {block.status === "error" ? (
        <BlockError onRetry={block.retry} />
      ) : !data ? (
        <>
          <Skeleton h={26} w="55%" />
          <Skeleton h={12} w="80%" />
        </>
      ) : (
        <TileBody data={data} metric={def.key} />
      )}
    </div>
  );
}

function TileBody({ data, metric }: { data: MetricPeriods; metric: string }) {
  const v = tileView(data, metric);
  if (v.kind === "reason") {
    return (
      <div className="small muted home-why" data-reason={data.reason ?? data.status}>
        {v.text}
        {v.link && (
          <>
            {" "}
            <Link to={v.link}>Подключения</Link>
          </>
        )}
      </div>
    );
  }
  return (
    <>
      <div className={`home-val${v.known ? "" : " muted"}`}>{v.value}</div>
      {v.change && <div className="small">{v.change}</div>}
      <div className="small faint">{v.caption}</div>
    </>
  );
}
