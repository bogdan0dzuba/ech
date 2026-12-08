import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createApi } from "./api";
import { ApiProvider } from "./api/context";
import { SessionProvider } from "./auth/session";
import App from "./App";
import "./styles.css";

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
