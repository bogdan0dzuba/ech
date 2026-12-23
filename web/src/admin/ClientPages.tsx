import { useMemo } from "react";
import { ApiProvider, useApi } from "../api/context";
import { PageEditPanel } from "../screens/PageEdit";
import { PageMergePanel } from "../screens/PageMerge";

/** Правка и объединение вышедших страниц клиента сотрудником: тот же экран, что у владельца, на маршрутах админки (раздел «Клиенты»). */
export default function ClientPagesPanel({ clientId, name, onClose }: { clientId: string; name: string; onClose: () => void }) {
  const api = useApi();
  const own = useMemo(() => ({ ...api, ...api.clientPageEdit(clientId), ...api.clientPageMerge(clientId) }), [api, clientId]);
  return (
    <section className="card stack" aria-labelledby="client-pages-title" data-testid="client-pages">
      <div className="panel-title">
        <h2 id="client-pages-title">Страницы сайта: {name}</h2>
        <button className="btn ghost sm" onClick={onClose}>Закрыть</button>
      </div>
      <ApiProvider api={own}><PageEditPanel staff /><PageMergePanel staff /></ApiProvider>
    </section>
  );
}
