import { Fragment, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError } from "../api/types";
import { ErrorState, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { SuperAdminOnlyNotice } from "./AdminOnly";
import "./EngineStatus.css";

function count(value: unknown): string {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0
    ? value.toLocaleString("ru-RU") : "нет данных";
}

function quantity(value: unknown): string {
  return typeof value === "number" && Number.isFinite(value) && value >= 0
    ? value.toLocaleString("ru-RU", { maximumFractionDigits: 2 }) : "нет данных";
}

function size(value: unknown): string {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0
    ? `${(value / 1024 ** 3).toLocaleString("ru-RU", { maximumFractionDigits: 2 })} ГиБ` : "нет данных";
}

function moment(value: unknown): string {
  if (typeof value !== "string" || !value) return "нет данных";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "нет данных";
  return date.toLocaleString("ru-RU", {
    timeZone: "Europe/Moscow", day: "2-digit", month: "2-digit", year: "numeric",
    hour: "2-digit", minute: "2-digit",
  }) + " МСК";
}

function Metrics({ title, rows, note, children }: { title: string; rows: [string, string][]; note?: string; children?: ReactNode }) {
  return (
    <section className="card stack" aria-label={title}>
      <h2>{title}</h2>
      <dl className="kv">
        {rows.map(([label, value]) => (
          <Fragment key={label}><dt>{label}</dt><dd>{value}</dd></Fragment>
        ))}
      </dl>
      {note && <p className="muted">{note}</p>}
      {children}
    </section>
  );
}

/** Показатели платформы без сведений отдельных клиентов. Сервер проверяет роль при каждом запросе. */
export default function EngineStatus() {
  const api = useApi();
  const q = useAsync(() => api.getEngineStatus(), [api]);
  return (
    <div className="stack-lg">
      <PageHead title="Состояние движка">
        <button className="btn" onClick={q.retry} disabled={q.status === "loading"}>Обновить</button>
      </PageHead>
      {q.status === "loading" && <LoadingBlock label="Загружаем состояние движка" />}
      {q.status === "error" && (q.error instanceof ApiRequestError && q.error.status === 403
        ? <SuperAdminOnlyNotice />
        : <ErrorState title="Не удалось загрузить состояние движка" onRetry={q.retry} />)}
      {q.status === "ready" && <>
        <p className="muted">Сводка на {moment(q.data?.generated_at)}</p>
        <div className="engine-status-grid">
        <Metrics title="Клиенты и сайты" rows={[
          ["Клиенты всего", count(q.data?.clients?.total)],
          ["Активные клиенты", count(q.data?.clients?.active)],
          ["Клиенты с активным подключением Яндекса", count(q.data?.connections?.yandex_active)],
          ["Сайты всего", count(q.data?.sites?.total)],
          ["Сайты без паузы", count(q.data?.sites?.enabled)],
          ["Уникальные домены активных сайтов", count(q.data?.sites?.unique_domains)],
        ]}><Link to="/admin/clients">Все клиенты</Link></Metrics>
        <Metrics title="Свежесть аналитики" rows={[
          ["Сайты с данными", count(q.data?.analytics?.sites_with_data)],
          ["Сайты без паузы, у которых нет данных за последние 24 часа", count(q.data?.sites?.without_data_24h)],
          ["Последний успешный сбор", moment(q.data?.analytics?.latest_at)],
        ]} note="Данные Search Console и Google Analytics в сводку не входят." />
        <Metrics title="Публикации" rows={[
          ["Статьи всего", count(q.data?.articles?.total)],
          ["Статьи с публикацией", count(q.data?.articles?.published)],
          ["Сайты с публикациями за 30 дней", count(q.data?.sites?.published_30d)],
        ]}><Link to="/admin/attention">Публикации, требующие решения</Link></Metrics>
        <Metrics title="Очередь и ошибки" rows={[
          ["Ожидают автопубликации", count(q.data?.queue?.queued)],
          ["Публикуются автоматически", count(q.data?.queue?.running)],
          ["Неудачные публикации", count(q.data?.errors?.publications)],
          ["Ошибки сбора аналитики", count(q.data?.errors?.analytics)],
        ]} note="В ожидание входят и те записи, для которых еще не наступил срок, требуется согласование или действует пауза." />
        <Metrics title="Мощность" rows={[
          ["Лимит клиентов за проход публикатора", count(q.data?.capacity?.publisher_clients_per_run)],
        ]} note="Лимит за проход не показывает фактическую скорость публикации." />
        <Metrics title="Ресурсы сервера приложения" rows={[
          ["Средняя нагрузка за минуту", quantity(q.data?.resources?.cpu_load_1m)],
          ["Доступные процессоры", count(q.data?.resources?.cpu_visible)],
          ["Доступная память", size(q.data?.resources?.ram_available_bytes)],
          ["Всего памяти", size(q.data?.resources?.ram_total_bytes)],
          ["Свободно на диске", size(q.data?.resources?.disk_free_bytes)],
          ["Размер диска", size(q.data?.resources?.disk_total_bytes)],
        ]} note="Показатели среды приложения. Доступность данных зависит от среды запуска." />
        </div>
      </>}
    </div>
  );
}
