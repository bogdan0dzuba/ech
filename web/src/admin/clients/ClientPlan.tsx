import { useRef, useState } from "react";
import type { AdminClientCard } from "../../api/types";
import { Section } from "../../ui/Hint";
import ServicePackagePanel from "../ServicePackage";
import { PlanCell } from "./parts";
import type { useClientPayments } from "./useClientPayments";

/** Тариф клиента вверху карточки: что назначено и оплачено, назначить и изменить здесь же. Меняет только раздел «ДДС и финансы». */
export function ClientPlan({ c, payments, canAssign, onChanged }: { c: AdminClientCard; payments: ReturnType<typeof useClientPayments>; canAssign: boolean; onChanged: () => void }) {
  const [open, setOpen] = useState(false);
  // Карточка перечитывается целиком, поэтому после закрытия окна и только если тариф меняли
  const changed = useRef(false);
  if (open) return (
    <Section label="Тариф клиента" className="cl-plan">
      <ServicePackagePanel clientId={c.id} name={c.name} onChanged={() => { changed.current = true; }}
        onClose={() => { setOpen(false); if (changed.current) onChanged(); }} />
    </Section>
  );
  return (
    <Section title="Тариф" label="Тариф клиента">
      <div className="row-between">
        <PlanCell c={{ id: c.id, plan: c.plan }} payments={payments} />
        {canAssign && <button type="button" className={`btn${c.plan ? "" : " primary"}`} onClick={() => setOpen(true)}>{c.plan ? "Изменить тариф" : "Назначить тариф"}</button>}
      </div>
    </Section>
  );
}
