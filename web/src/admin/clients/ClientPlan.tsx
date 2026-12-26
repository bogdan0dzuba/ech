import { useRef, useState } from "react";
import type { AdminClientCard } from "../../api/types";
import { Section } from "../../ui/Hint";
import ServicePackagePanel from "../ServicePackage";
import { PlanCell } from "./parts";
import type { useClientPayments } from "./useClientPayments";
import { domainOf } from "./view";

/** Тариф клиента вверху карточки: что назначено и оплачено, назначить и изменить здесь же. Меняет тот, кто назначает тарифы (roles.canSetPlan). */
export function ClientPlan({ c, payments, canAssign, onChanged }: { c: AdminClientCard; payments: ReturnType<typeof useClientPayments>; canAssign: boolean; onChanged: () => void }) {
  const [open, setOpen] = useState(false);
  // Карточка перечитывается целиком, поэтому после закрытия окна и только если тариф меняли
  const changed = useRef(false);
  // Ответ пришел, когда окно уже закрыли: ждать закрытия незачем
  const shown = useRef(false);
  const show = (on: boolean) => { shown.current = on; setOpen(on); };
  if (open) return (
    <Section label="Тариф клиента" className="cl-plan">
      <ServicePackagePanel clientId={c.id} name={domainOf(c.site?.url ?? null) ?? c.name} onChanged={() => { if (shown.current) changed.current = true; else onChanged(); }}
        onClose={() => { show(false); if (changed.current) { changed.current = false; onChanged(); } }} />
    </Section>
  );
  return (
    <Section title="Тариф" label="Тариф клиента">
      <div className="row-between">
        <PlanCell c={{ id: c.id, plan: c.plan }} payments={payments} />
        {canAssign && <button type="button" className={`btn${c.plan ? "" : " primary"}`} onClick={() => show(true)}>{c.plan ? "Изменить тариф" : "Назначить тариф"}</button>}
      </div>
    </Section>
  );
}
