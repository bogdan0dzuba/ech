import { useState } from "react";
import { useApi } from "../api/context";
import type { AdminClient } from "../api/types";
import { Badge, Banner, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import { aiKeyErrorText, isAdminOnly, isSectionClosed } from "./aiKeys";

const YANDEX: Record<NonNullable<AdminClient["yandex"]>, { label: string; tone?: "ok" | "warn" }> = {
  connected: { label: "Подключен", tone: "ok" },
  action_required: { label: "Нужно действие", tone: "warn" },
  revoked: { label: "Отозван" },
};

/** Список клиентов только для чтения (Issue #192). Оплат, статусов аккаунта и входа в кабинет клиента пока нет: их не показываем. */
export default function Clients() {
  const api = useApi();
  const [page, setPage] = useState(0);
  const q = useAsync(() => api.listClients(page * 100), [api, page]);
  const head = <PageHead title="Клиенты" sub="Кто подключен к Echo AI. Только просмотр: оплат и входа в кабинет клиента пока нет." />;

  if (q.status === "loading") return <div className="stack-lg">{head}<LoadingBlock rows={4} label="Загружаем клиентов" /></div>;
  if (q.status === "error") {
    if (isAdminOnly(q.error)) return <AdminOnlyNotice />;
    if (isSectionClosed(q.error)) return <SectionClosedNotice />;
    return <div className="stack-lg">{head}<ErrorState title="Не удалось загрузить клиентов" hint={aiKeyErrorText(q.error)} onRetry={q.retry} /></div>;
  }
  const { total, with_site, yandex_connected, items } = q.data;
  return (
    <div className="stack-lg">
      {head}
      <Banner kind="admin">
        Всего клиентов: {total}. С сайтом: {with_site}. Яндекс подключен: {yandex_connected}. Данных об оплате нет: это не «просрочено» и не «оплачено».
      </Banner>
      {items.length === 0 ? (
        <EmptyState title="Нет данных">{page > 0 ? "На этой странице клиентов нет." : "Клиентов пока нет."}</EmptyState>
      ) : (
        <div className="table-wrap">
          <table className="t">
            <thead>
              <tr>
                <th>Клиент</th>
                <th>Сайт</th>
                <th>Создан</th>
                <th>Последний вход</th>
                <th>Яндекс</th>
              </tr>
            </thead>
            <tbody>
              {items.map((c) => {
                const ya = c.yandex ? YANDEX[c.yandex] : null;
                return (
                  <tr key={c.id}>
                    <td>{c.name}</td>
                    <td>{c.site_url ? c.site_url.replace(/^https?:\/\//, "") : "не указан"}</td>
                    <td className="nowrap">{fmtDate(c.created_at)}</td>
                    <td className="nowrap">{c.last_login_at ? fmtDate(c.last_login_at) : "не входил"}</td>
                    <td>{ya ? <Badge tone={ya.tone}>{ya.label}</Badge> : <Badge plain>Нет подключения</Badge>}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <div className="row">
        <button className="btn" disabled={page === 0} onClick={() => setPage(page - 1)}>
          Назад
        </button>
        <button className="btn" disabled={(page + 1) * 100 >= total} onClick={() => setPage(page + 1)}>
          Дальше
        </button>
      </div>
    </div>
  );
}
