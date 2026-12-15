import { useState } from "react";
import { Badge, Banner } from "../ui/kit";
import { hideOthersLabel, inOtherProjectNote, OTHERS_NOTE, resourceKind, showOthersLabel, UNCHECKED_NOTE, type ResourceFlags } from "../resources";

/**
 * Другие ресурсы этого аккаунта (Issue #494): по умолчанию скрыты, открываются по ссылке. Выбрать их нельзя:
 * одна строка «относятся к другому сайту», а у непроверенных своя пометка.
 */
export function OthersToggle<T extends ResourceFlags>({ items, idOf, render }: { items: readonly T[]; idOf: (x: T) => string; render: (x: T) => React.ReactNode }) {
  const [open, setOpen] = useState(false);
  if (items.length === 0) return null;
  const foreign = items.filter((x) => resourceKind(x) === "foreign");
  const unchecked = items.filter((x) => resourceKind(x) !== "foreign");
  return (
    <div className="stack">
      <div>
        <button type="button" className="btn ghost sm" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? hideOthersLabel : showOthersLabel(items.length)}
        </button>
      </div>
      {open && (
        <div className="stack" role="group" aria-label="Другие ресурсы этого аккаунта">
          {foreign.length > 0 && <p className="small muted">Не выбираются: {OTHERS_NOTE}.</p>}
          {foreign.map((x) => (
            <div key={idOf(x)} className="pick-static">
              {render(x)}
            </div>
          ))}
          {unchecked.map((x) => (
            <div key={idOf(x)} className="pick-static">
              {render(x)}
              <div className="sub">Не выбирается: {UNCHECKED_NOTE}.</div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/** Подпись к ресурсу в списке: занят другим проектом, не удалось проверить. Подходящему ничего не добавляет. */
export function ResourceNote({ x }: { x: ResourceFlags }) {
  const kind = resourceKind(x);
  if (kind === "in_other_project" && x.in_other_project) return <div className="sub">Не выбирается: {inOtherProjectNote(x.in_other_project)}.</div>;
  if (kind === "unchecked") return <div className="sub">Не выбирается: {UNCHECKED_NOTE}.</div>;
  return null;
}

/** Выбранный раньше ресурс, который не относится к сайту: молча не снимаем, предлагаем заменить. */
export function StaleChoice({
  what,
  replacement,
  none,
  onClear,
  clearing = false,
}: {
  what: React.ReactNode;
  replacement: { label: React.ReactNode; onReplace: () => void } | null;
  none: React.ReactNode;
  /** Явное снятие выбора (если экран его умеет). Без действия клиента выбор не снимается. */
  onClear?: () => void;
  clearing?: boolean;
}) {
  return (
    <Banner kind="warn">
      <b>{what}</b> не относится к вашему сайту. {replacement ? (
        <>
          Подходящий найден: {replacement.label}.{" "}
          <button type="button" className="btn sm" onClick={replacement.onReplace}>
            Заменить на него
          </button>
        </>
      ) : (
        none
      )}
      {onClear && (
        <>
          {" "}
          <button type="button" className="btn sm ghost" disabled={clearing} onClick={onClear}>
            {clearing ? "Снимаем…" : "Снять выбор"}
          </button>
        </>
      )}
    </Banner>
  );
}

export const fitBadge = <Badge tone="ok">Совпадает с вашим сайтом</Badge>;
