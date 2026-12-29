import { type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type EngineState } from "../api/types";
import { ErrorState, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { SuperAdminOnlyNotice } from "./AdminOnly";
import { fmtDateTime } from "./aiKeysModel";

const PROVIDERS = { yandex: "Яндекс", google: "Google" } as const;
const SITE = [
  ["connected", "подключен"],
  ["action_required", "ждем действия клиента"],
  ["developer_pending", "ждем разработчика клиента"],
  ["team_pending", "ход за нами"],
  ["manual", "клиент публикует сам"],
  ["error", "подключение сломалось"],
  ["no_site", "сайт не указан"],
] as const;
const CHANNELS = [["tg", "Telegram"], ["vk", "ВКонтакте"], ["threads", "Threads"]] as const;
const SOURCES = [["goals", "Метрика"], ["indexing", "Вебмастер"], ["google_search", "Google Search Console"],
  ["google_traffic", "Google Analytics"], ["speed", "Скорость сайта"]] as const;
const SOURCE_STATES = [
  ["ok", "собираются"],
  ["stale", "устарели"],
  ["pending", "ждут первого сбора"],
  ["error", "сбой сбора"],
  ["action_required", "нужно действие клиента"],
  ["no_data", "данных нет"],
  ["not_connected", "не подключено"],
] as const;
const PUBLICATIONS = [
  ["published", "Вышли"],
  ["pending", "Назначены, ждут выхода"],
  ["publishing", "Выходят сейчас"],
  ["awaiting", "Ждут подтверждения выхода"],
  ["failed", "Не вышли"],
  ["unknown", "Исход неизвестен"],
] as const;

/** «подключение сломалось 2, ждем действия клиента 1»: только то, чего больше нуля. */
function listed(counts: Record<string, number>, names: readonly (readonly [string, string])[]): string {
  const known = new Set(names.map(([code]) => code));
  const rest = Object.entries(counts).filter(([code]) => !known.has(code));
  const parts = [...names.map(([code, name]) => [name, counts[code] ?? 0] as const), ...rest]
    .filter(([, n]) => n > 0).map(([name, n]) => `${name}: ${n}`);
  return parts.join(", ") || "нет";
}

interface Todo { text: string; n?: number; to?: string }

/** Прогон фоновых работ идет раз в 5 минут: час без отметок значит, что он стоит. */
function quiet(s: EngineState): boolean {
  const last = Date.parse(s.jobs.last_run_at ?? "");
  return !(Date.parse(s.generated_at) - last < 3600_000);
}

/** Все, что само не разрешится: по строке на причину, с переходом туда, где это решают. */
function todos(s: EngineState): Todo[] {
  const clients = "/admin/clients";
  const decisions = "/admin/clients#decisions";
  const p = s.publications;
  const a = s.attention;
  // одна свежая ошибка человека не ждет: берем только те, о которых уже пишет и оповещение команде
  const stuck = s.jobs.failing.filter((j) => j.overdue).length + s.jobs.silent.length;
  const rows: (Todo | false)[] = [
    p.publisher === "hold" && { text: "Публикация остановлена после восстановления базы" },
    p.publisher === "off" && { text: "Публикатор не запускался последнее время" },
    a.unknown_needs_human > 0 && { text: "Неясно, вышла ли публикация", n: a.unknown_needs_human, to: decisions },
    a.failed > 0 && { text: "Публикация не вышла", n: a.failed, to: decisions },
    a.awaiting_needs_human > 0 && { text: "Выход не подтверждается", n: a.awaiting_needs_human, to: decisions },
    a.revision_requested > 0 && { text: "Клиент просит доработать статью", n: a.revision_requested, to: decisions },
    a.rejected > 0 && { text: "Клиент отклонил статью", n: a.rejected, to: decisions },
    p.restore_check > 0 && { text: "Публикации ждут сверки после восстановления базы", n: p.restore_check },
    p.alerts_overdue > 0 && { text: "Оповещения о публикациях не доставлены больше часа", n: p.alerts_overdue },
    ...Object.entries(PROVIDERS).map(([code, name]) => {
      const n = s.connections[code as keyof typeof PROVIDERS].needs_action;
      return n > 0 && { text: `Нужно переподключить ${name}`, n, to: clients };
    }),
    s.channels_broken > 0 && { text: "Нужно переподключить канал анонсов", n: s.channels_broken, to: clients },
    ...SOURCES.map(([code, name]) => {
      const n = (s.sources[code].error ?? 0) + (s.sources[code].stale ?? 0);
      return n > 0 && { text: `${name}: сбор со сбоем или числа устарели`, n, to: clients };
    }),
    (s.site.error ?? 0) > 0 && { text: "Сломалось подключение сайта", n: s.site.error, to: clients },
    (s.site.team_pending ?? 0) > 0 && { text: "Подключение сайта ждет нас", n: s.site.team_pending, to: clients },
    quiet(s) && { text: "Фоновые работы давно не отмечались" },
    stuck > 0 && { text: "Фоновые работы долго не удаются, подробности ниже", n: stuck },
    s.clients.failed > 0 && { text: "Клиентов не удалось посчитать", n: s.clients.failed },
  ];
  return rows.filter((x): x is Todo => Boolean(x));
}

function Card({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="card stack" aria-label={title}>
      <div className="panel-title"><h2>{title}</h2></div>
      {children}
    </section>
  );
}

function Rows({ rows }: { rows: (readonly [string, ReactNode])[] }) {
  return (
    <dl className="kv">
      {rows.map(([label, value]) => [<dt key={`t${label}`}>{label}</dt>, <dd key={`d${label}`}>{value}</dd>])}
    </dl>
  );
}

function State({ s }: { s: EngineState }) {
  const wait = todos(s);
  const { total, deleted } = s.clients;
  return (
    <>
      <p className="muted">
        На {fmtDateTime(s.generated_at)}. Клиентов: {total}{deleted > 0 && <>, удаленные ({deleted}) не считаются</>}.
      </p>
      <Card title="Требует человека">
        {wait.length === 0 ? <p>Сейчас ничего не ждет человека.</p> : (
          <ul className="list fin-more-list">
            {wait.map((x) => (
              <li key={x.text} className="fin-more">
                <span className="fin-more-text">{x.to ? <Link to={x.to}>{x.text}</Link> : <span>{x.text}</span>}</span>
                {x.n !== undefined && <b>{x.n}</b>}
              </li>
            ))}
          </ul>
        )}
      </Card>
      <Card title="Подключения">
        <Rows rows={[
          ...Object.entries(PROVIDERS).map(([code, name]) => {
            const c = s.connections[code as keyof typeof PROVIDERS];
            const more = listed({ needs_action: c.needs_action, revoked: c.revoked, none: c.none },
              [["needs_action", "нужно переподключить"], ["revoked", "отключено"], ["none", "не подключали"]]);
            return [name, `подключен у ${c.active} из ${total}${more === "нет" ? "" : `; ${more}`}`] as const;
          }),
          ["Сайт", listed(s.site, SITE)] as const,
          ["Анонсы включены", listed(s.channels, CHANNELS)] as const,
        ]} />
      </Card>
      <Card title="Сбор данных">
        <Rows rows={SOURCES.map(([code, name]) => [name, listed(s.sources[code], SOURCE_STATES)] as const)} />
        <p className="muted small">Числа Google видит только тот, кто ведет сайт: здесь только идет ли сбор.</p>
      </Card>
      <Card title="Публикации">
        <Rows rows={[
          ...PUBLICATIONS.filter(([code]) => code === "published" || code === "pending" || (s.publications.statuses[code] ?? 0) > 0)
            .map(([code, name]) => [name, s.publications.statuses[code] ?? 0] as const),
        ]} />
        <p className="muted small">Счет по всем площадкам за все время. В назначенных есть и те, чья дата еще не наступила.</p>
      </Card>
      <Card title="Фоновые работы">
        <p>
          Отчитались {s.jobs.known} из {s.jobs.total}. Последний прогон: {s.jobs.last_run_at ? fmtDateTime(s.jobs.last_run_at) : "не было"}.{" "}
          {s.jobs.failing.length + s.jobs.silent.length === 0 && s.jobs.known > 0 && !quiet(s)
            && (s.jobs.known < s.jobs.total ? "У отчитавшихся сбоев нет." : "Сбоев нет.")}
        </p>
        {s.jobs.failing.length + s.jobs.silent.length > 0 && (
          <Rows rows={[
            ...s.jobs.failing.map((j) => [j.title,
              `ошибок подряд: ${j.errors}, удачный проход: ${j.last_ok_at ? fmtDateTime(j.last_ok_at) : "не было"}`] as const),
            ...s.jobs.silent.map((j) => [j.title, "перестала отмечаться"] as const),
          ]} />
        )}
      </Card>
    </>
  );
}

/** «Состояние движка» (Issue #1100): вся платформа одними счетчиками, без клиентов по именам. Только суперадмину, роль проверяет сервер. */
export default function EngineStatus() {
  const api = useApi();
  const q = useAsync(() => api.getEngineState(), [api]);
  return (
    <div className="stack-lg">
      <PageHead title="Состояние движка">
        <button type="button" className="btn" onClick={q.retry} disabled={q.status === "loading"}>Обновить</button>
      </PageHead>
      {q.status === "loading" && <LoadingBlock label="Считаем состояние движка" />}
      {q.status === "error" && (q.error instanceof ApiRequestError && q.error.status === 403
        ? <SuperAdminOnlyNotice />
        : <ErrorState title="Не удалось загрузить состояние движка" onRetry={q.retry} />)}
      {q.status === "ready" && <State s={q.data} />}
    </div>
  );
}
