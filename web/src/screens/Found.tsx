import { useState } from "react";
import type { SiteProbe } from "../api/types";
import { useSessionOptional } from "../auth/session";
import { foundRows, LABEL, providerAccess, type FoundRow } from "../found";
import { providerHasSteps, UNKNOWN_PROVIDER_HINT, UNKNOWN_PROVIDER_QUESTION } from "../providers";
import { Badge, fmtDate } from "../ui/kit";
import { ConnectAccessHelp } from "./ConnectAccessHelp";
import type { SetupLeads } from "../setupLead";
import { ProviderGuide } from "./ProviderGuide";
import { withContact } from "../ui/contact";

/** Статус показан словом (метка) и цветом: цвет не единственный признак. */
function StatusBadge({ row }: { row: FoundRow }) {
  const tone = row.status === "found" ? "ok" : row.label === LABEL.unknown ? "warn" : undefined;
  return <Badge tone={tone}>{row.label}</Badge>;
}

/**
 * Карточка «Что мы нашли» (Issue #496, #498): простыми словами, что проба увидела на сайте и у домена. Строки из пробы;
 * следующий шаг по доступам (ConnectAccessHelp) учитывает еще подключения и сайт из сеанса. Сетевых запросов экран не делает. «Не удалось проверить» и «Не проверялось» показываются отдельно от «Не нашли».
 */
export function Found({ probe, leads }: { probe: SiteProbe; leads?: SetupLeads }) {
  const [open, setOpen] = useState(false);
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : undefined;
  const rows = foundRows(probe);
  const access = providerAccess(probe);
  // Выбор шагов: у провайдера с подтвержденным путем кнопка «как добавить запись»; без шагов (RU-CENTER, REG.RU хостинг) только справка;
  // у старых серверов Selectel предупреждение уже в строке, кнопки нет.
  const canGuide = access.kind === "provider" && !access.legacy;
  const hasSteps = access.kind === "provider" && providerHasSteps(access.provider);
  const openLabel = hasSteps ? "Показать, как добавить запись у вашего провайдера" : "Показать справку провайдера";
  return (
    <section className="found" aria-labelledby="found-h">
      <div className="row-between">
        <h3 id="found-h" style={{ fontSize: 16 }}>
          Что мы нашли
        </h3>
        {probe.checked_at && <span className="small muted">Проверено {fmtDate(probe.checked_at)}</span>}
      </div>
      <ul className="found-list">
        {rows.map((r) => (
          <li key={r.id} className="found-row" data-row={r.id} data-status={r.status}>
            <span className="found-title">{r.title}</span>
            <span className="found-text">{r.text}</span>
            <StatusBadge row={r} />
            {r.warning && (
              <span className="found-warn" role="note">
                {r.warning}
              </span>
            )}
          </li>
        ))}
      </ul>
      {access.kind === "unknown" && (
        <p className="hint" style={{ margin: 0 }}>
          {UNKNOWN_PROVIDER_QUESTION} {UNKNOWN_PROVIDER_HINT} {withContact("Если не уверены, напишите нам.")}
        </p>
      )}
      <ConnectAccessHelp key={probe.url} probe={probe} me={me} leads={leads} />
      {canGuide && (
        <div className="stack">
          <div>
            <button type="button" className="btn sm found-toggle" aria-expanded={open} aria-controls="found-guide" onClick={() => setOpen((v) => !v)}>
              {open ? "Скрыть инструкцию провайдера" : openLabel}
            </button>
          </div>
          <div id="found-guide" hidden={!open}>
            {open && <ProviderGuide access={access} mode="preview" />}
          </div>
        </div>
      )}
    </section>
  );
}
