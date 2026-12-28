import { Link, useLocation } from "react-router-dom";
import type { AdminAttention, AdminDeletionList } from "../../api/types";
import { fmtDate } from "../../ui/kit";
import { useMe } from "../../auth/session";
import { attentionCount } from "../attentionModel";
import { RECEIPTS_PATH, useReceiptsWaiting } from "../Receipts";

/**
 * Строка «Ждет решения» над списком клиентов: по ссылке на каждое дело, которое не решить в строке клиента. Нечего решать: строки нет.
 * Сами разделы стоят под списком. undefined: еще грузится, null: не загрузилось, об этом говорим здесь же.
 */
export function Waiting({ attention, deletions }: { attention?: AdminAttention | null; deletions?: AdminDeletionList | null }) {
  const { search } = useLocation();
  const receipts = useReceiptsWaiting();
  const items: { label: string; note: string; to: Parameters<typeof Link>[0]["to"] }[] = [];
  const boss = useMe().platform_role === "super_admin";
  const income = receipts === null ? "не загрузилось" : receipts === "no_account" ? `не выбран счет${boss ? "" : ", его выбирает владелец"}` : [receipts && receipts.total > 0 && String(receipts.total), receipts?.read_failed && "выписка не прочиталась"].filter(Boolean).join(", ");
  if (income) items.push({ label: "Поступления без клиента", note: income, to: receipts === "no_account" && boss ? "/admin/telegram-bot#bank" : RECEIPTS_PATH });

  const formats = attention?.formats.length ?? 0;
  if (formats > 0) items.push({ label: "Формат статей", note: String(formats), to: { search, hash: "#decisions" } });

  const decisions = attention && attentionCount({ ...attention, formats: [] });
  const note = attention === null ? "не загрузилось" : [decisions && decisions.count > 0 && `${decisions.cut ? "не менее " : ""}${decisions.count}`, attention?.counts_incomplete && "прочитано не все"].filter(Boolean).join(", ");
  if (note) items.push({ label: "Публикации и правки", note, to: { search, hash: "#decisions" } });

  // одобренная заявка: удаление выполняет человек, срок 30 дней от подачи; ближайший срок первым
  const due = (deletions?.items ?? []).filter((d) => d.delete_near && d.delete_by).map((d) => d.delete_by!).sort();
  const asked = deletions === null ? "не загрузилось" : [(deletions?.counts.new ?? 0) > 0 && `новых ${deletions!.counts.new}`, due.length > 0 && `удалить до ${fmtDate(due[0])}: ${due.length}`].filter(Boolean).join(", ");
  if (asked) items.push({ label: "Заявки на удаление", note: asked, to: { search, hash: "#deletion" } });

  if (items.length === 0) return null;
  return (
    <nav className="cl-waiting" aria-label="Ждет решения">
      <b>Ждет решения</b>
      {items.map((x) => <Link key={x.label} to={x.to}>{x.label} · {x.note}</Link>)}
    </nav>
  );
}
