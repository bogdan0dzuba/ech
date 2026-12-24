import "./styles/all";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createApi } from "./api";
import { ApiProvider } from "./api/context";
import { SessionProvider } from "./auth/session";
import { capturePendingKey } from "./auditKey";
import App from "./App";
import { loadScreens } from "./screenLoad";
import Handoff, { isHandoffPath } from "./screens/Handoff";
import { ToastHost } from "./ui/kit";
import { CrashGuard } from "./ui/CrashGuard";

if (isHandoffPath(window.location.pathname)) {
  // задание помощнику по ссылке (docs/CONNECT-HANDOFF.md): без API, сессии и проверки входа, страница ничего не
  // запрашивает у сервера; данные только в части адреса после #
  createRoot(document.getElementById("root")!).render(
    <StrictMode>
      <CrashGuard>
        <Handoff />
        <ToastHost />
      </CrashGuard>
    </StrictMode>,
  );
} else {
  loadScreens(window.location.pathname);
  capturePendingKey(); // ключ отчета аудита из #audit=… откладываем до входа и убираем из адреса
  createApi().then((api) => {
    createRoot(document.getElementById("root")!).render(
      <StrictMode>
        <CrashGuard>
          <ApiProvider api={api}>
            <SessionProvider>
              <App />
            </SessionProvider>
          </ApiProvider>
        </CrashGuard>
      </StrictMode>,
    );
  });
}
