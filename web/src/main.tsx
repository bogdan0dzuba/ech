import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createApi } from "./api";
import { ApiProvider } from "./api/context";
import { SessionProvider } from "./auth/session";
import { capturePendingKey } from "./auditKey";
import App from "./App";
import "./styles.css";

capturePendingKey(); // ключ отчета аудита из #audit=… откладываем до входа и убираем из адреса
createApi().then((api) => {
  createRoot(document.getElementById("root")!).render(
    <StrictMode>
      <ApiProvider api={api}>
        <SessionProvider>
          <App />
        </SessionProvider>
      </ApiProvider>
    </StrictMode>,
  );
});
