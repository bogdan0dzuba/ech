import { Component, lazy, Suspense, type ReactNode } from "react";
import { isAdmin, useMe } from "../auth/session";
import { ErrorState, LoadingBlock } from "../ui/kit";
import { AdminOnlyNotice } from "./AdminOnly";

// Код админки грузится отдельным чанком: клиент без роли его не скачивает (scripts/check-bundle.mjs это проверяет).
const AiKeys = lazy(() => import("./AiKeys"));

class ChunkBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    if (this.state.failed) {
      return <ErrorState title="Не удалось загрузить раздел" hint="Проверьте интернет и обновите страницу." onRetry={() => window.location.reload()} />;
    }
    return this.props.children;
  }
}

/** /admin/ai-keys. Сервер все равно проверяет роль на каждом запросе: это только удобство интерфейса. */
export default function AdminAiKeysRoute() {
  const me = useMe();
  if (!isAdmin(me.platform_role)) return <AdminOnlyNotice />;
  return (
    <ChunkBoundary>
      <Suspense fallback={<LoadingBlock rows={4} label="Загружаем раздел" />}>
        <AiKeys />
      </Suspense>
    </ChunkBoundary>
  );
}
