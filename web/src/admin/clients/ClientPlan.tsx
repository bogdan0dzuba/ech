import { useEffect, useRef } from "react";
import type { AdminClientCard } from "../../api/types";
import ServicePackagePanel from "../ServicePackage";
import { PlanCell } from "./parts";
import type { useClientPayments } from "./useClientPayments";
import { domainOf } from "./view";

/** Тариф клиента в «Действиях» карточки: что назначено и оплачено, назначить и изменить здесь же. Меняет тот, кто назначает тарифы (roles.canSetPlan). */
export function ClientPlan({ c, payments, canAssign, open, setOpen, onChanged }: { c: AdminClientCard; payments: ReturnType<typeof useClientPayments>; canAssign: boolean; open: boolean; setOpen: (open: boolean) => void; onChanged: () => void }) {
  // Карточка перечитывается целиком, поэтому после закрытия окна и только если тариф меняли
  const changed = useRef(false);
  // Ответ пришел, когда окно уже закрыли: ждать закрытия незачем
  const shown = useRef(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    shown.current = open;
    if (open) box.current?.scrollIntoView?.({ block: "nearest" }); // окно открывают и сверху карточки, из «Что мешает»
    // закрыли окно любой кнопкой, не только его собственной
    else if (changed.current) { changed.current = false; onChanged(); }
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps
  if (open) return (
    <div className="cl-plan" role="region" aria-label="Тариф клиента" ref={box}>
      <ServicePackagePanel clientId={c.id} name={domainOf(c.site?.url ?? null) ?? c.name} onChanged={() => { if (shown.current) changed.current = true; else onChanged(); }}
        onClose={() => setOpen(false)} />
    </div>
  );
  return (
    <div role="region" aria-label="Тариф клиента">
      <div className="row-between">
        <PlanCell c={{ id: c.id, plan: c.plan }} payments={payments} />
        {canAssign && <button type="button" className={`btn${c.plan ? "" : " primary"}`} onClick={() => setOpen(true)}>{c.plan ? "Изменить тариф" : "Назначить тариф"}</button>}
      </div>
    </div>
  );
}
