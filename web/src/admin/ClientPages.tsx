import { useMemo, useRef } from "react";
import { ApiProvider, useApi } from "../api/context";
import { PageEditPanel } from "../screens/PageEdit";
import { PageMergePanel } from "../screens/PageMerge";
import ManualMarksPanel from "./ManualMarks";
import OldPostsPanel from "./OldPosts";
import WebmasterDetailsPanel from "./WebmasterDetails";

/** Страницы сайта клиента для сотрудника: что пишет о сайте Яндекс Вебмастер, ручные отметки «вышло», затем правка и объединение вышедших страниц (тот же экран, что у владельца, на маршрутах админки, раздел «Клиенты») и старые записи WordPress. */
export default function ClientPagesPanel({ clientId, name, onClose }: { clientId: string; name: string; onClose: () => void }) {
  const api = useApi();
  const guard = useRef<(() => boolean) | null>(null); // набранный текст статьи: спросить, прежде чем закрыть
  const own = useMemo(() => ({ ...api, ...api.clientPageEdit(clientId), ...api.clientPageMerge(clientId) }), [api, clientId]);
  return (
    <section className="card stack" aria-labelledby="client-pages-title" data-testid="client-pages">
      <div className="panel-title">
        <h2 id="client-pages-title">Страницы сайта: {name}</h2>
        <button className="btn ghost sm" onClick={() => { if (guard.current?.() !== false) onClose(); }}>Закрыть</button>
      </div>
      <WebmasterDetailsPanel clientId={clientId} />
      <ManualMarksPanel clientId={clientId} />
      <OldPostsPanel clientId={clientId} guard={guard} />
      <ApiProvider api={own}><PageEditPanel staff /><PageMergePanel staff /></ApiProvider>
    </section>
  );
}
