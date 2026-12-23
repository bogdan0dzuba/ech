import { type ReactNode } from "react";
import { Banner } from "./kit";

/** Второй шаг кнопки «Отключить»: что именно пропадет и две кнопки. */
export function ConfirmOff({ children, busy, working = busy, onYes, onNo }: {
  children: ReactNode;
  busy: boolean;
  /** Идет именно отключение, а не другое действие экрана. */
  working?: boolean;
  onYes: () => void;
  onNo: () => void;
}) {
  return (
    <Banner kind="warn">
      {children}
      <span className="row" style={{ marginTop: 10 }}>
        <button className="btn danger sm" onClick={onYes} disabled={busy}>
          {working ? "Отключаем…" : "Да, отключить"}
        </button>
        <button className="btn ghost sm" onClick={onNo} disabled={busy}>
          Не отключать
        </button>
      </span>
    </Banner>
  );
}
