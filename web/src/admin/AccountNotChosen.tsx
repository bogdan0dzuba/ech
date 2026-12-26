import { Link } from "react-router-dom";
import { useMe } from "../auth/session";
import { EmptyState } from "../ui/kit";

/** Счет Echo AI не выбран: владельцу даем ссылку на выбор, остальным говорим, кто выбирает. */
export default function AccountNotChosen({ children }: { children: string }) {
  const boss = useMe().platform_role === "super_admin";
  return (
    <EmptyState title="Счет Echo AI не выбран">
      {children} {boss ? <Link to="/admin/telegram-bot#bank">Выбрать счет</Link> : "Владелец выбирает его в «Настройках», «Банк»."}
    </EmptyState>
  );
}
