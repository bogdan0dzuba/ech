// Раздел прежней анкеты на другом экране (решение 935, раздел 6.5): при включенном «О компании» каналы публикации
// живут в «Подключениях», контактное лицо в «Настройки -> Аккаунт». Хранение прежнее: brief.channels и brief.contact_*,
// запись прежним PUT /api/brief, поэтому схема выгрузки, удаление данных и проверки не меняются.
import { useState } from "react";
import { useApi } from "../api/context";
import type { Brief as BriefDto } from "../api/types";
import { useSessionOptional } from "../auth/session";
import { BRIEF_SECTIONS } from "../brief-fields";
import { draftOwner } from "../briefDrafts";
import { errorText } from "../errors";
import { ErrorState, LoadingBlock, useAsync } from "../ui/kit";
import { Section } from "./Brief";
import { useCompanyOn } from "./companyProfile/useCompanyOn";
import { readOnly } from "../roles";

export function BriefPart({ section }: { section: "channels" | "contact" }) {
  const api = useApi();
  const q = useAsync(() => api.getBrief(), [api]);
  const [override, setOverride] = useState<BriefDto | null>(null);
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : null;
  const owner = me && !readOnly(me) ? draftOwner(me.user.id, me.client.id) : null;
  const def = BRIEF_SECTIONS.find((s) => s.id === section)!;
  if (q.status === "loading") return <LoadingBlock rows={2} label={`Загружаем: ${def.title}`} />;
  if (q.status === "error") return <ErrorState title={`Не удалось загрузить: ${def.title}`} hint={errorText(q.error)} onRetry={q.retry} />;
  return <Section def={section === "contact" ? { ...def, title: "Контактное лицо" } : def} saved={(override ?? q.data).data} owner={owner} onSaved={setOverride} readOnly={me !== null && readOnly(me)} />;
}

/** Раздел показывается здесь, только когда «О компании» включено для клиента; иначе он в прежней анкете. */
export function BriefPartIfMoved({ section }: { section: "channels" | "contact" }) {
  const { on } = useCompanyOn();
  return on ? <BriefPart section={section} /> : null;
}
