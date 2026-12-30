import { useEffect, useState } from "react";
import { BRAND } from "../brand";
import { agentConnectPrompt, developerSpec, parseHandoffHash } from "../connectPrompts";
import { toast } from "../ui/kit";

/**
 * Страница задания по ссылке без входа (/handoff#v=1&for=dev&site=...): разработчик или ИИ-агент клиента открывает ее
 * по ссылке из кабинета. Все данные в части адреса после #: браузер ее на сервер не отправляет. Страница рисуется вне
 * оболочки кабинета (main.tsx: без API и сессии), к серверу не обращается и собирает текст теми же функциями, что кабинет. Ссылка с чужими или испорченными значениями не
 * показывает ничего, кроме «ссылка неполная».
 */
/** Путь страницы задания: main.tsx рисует ее отдельно от кабинета, без API, сессии и запроса /api/me. */
export const isHandoffPath = (pathname: string) => pathname.replace(/\/+$/, "") === "/handoff";

export default function Handoff() {
  const [hash, setHash] = useState(() => window.location.hash);
  useEffect(() => {
    const on = () => setHash(window.location.hash);
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  const parsed = parseHandoffHash(hash, `${window.location.origin}/connect`);
  const text = parsed ? (parsed.kind === "dev" ? developerSpec(parsed.ctx) : agentConnectPrompt(parsed.ctx)) : null;
  useEffect(() => {
    document.title = parsed ? `${parsed.kind === "dev" ? "Инструкция для разработчика" : "Задание для ИИ-агента"} · ${BRAND}` : BRAND;
  }, [parsed?.kind]); // eslint-disable-line react-hooks/exhaustive-deps
  async function copy() {
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      toast("Текст скопирован");
    } catch {
      toast("Не удалось скопировать: выделите текст вручную");
    }
  }
  return (
    <main className="stack" style={{ maxWidth: 880, margin: "0 auto", padding: "24px 16px" }}>
      {parsed && text ? (
        <>
          <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 12 }}>
            <h1 style={{ margin: 0, fontSize: 22 }}>{parsed.kind === "dev" ? "Инструкция для разработчика" : "Задание для ИИ-агента"}</h1>
            <button type="button" className="btn primary" onClick={() => void copy()}>
              Скопировать текст
            </button>
          </div>
          <p className="small muted" style={{ margin: 0 }}>
            Подключение сайта {parsed.ctx.siteUrl} к автоматической публикации статей {BRAND}. Паролей и ключей здесь нет и передавать их не нужно.
          </p>
          <pre className="ai-task-text mono small" style={{ maxHeight: "none" }} data-handoff-page>
            {text}
          </pre>
        </>
      ) : (
        <>
          <h1 style={{ margin: 0, fontSize: 22 }}>Ссылка неполная</h1>
          <p className="muted" style={{ margin: 0 }}>Попросите владельца сайта отправить ссылку заново из кабинета {BRAND}: кнопка «Инструкция для разработчика», затем «Скопировать ссылку».</p>
        </>
      )}
    </main>
  );
}
