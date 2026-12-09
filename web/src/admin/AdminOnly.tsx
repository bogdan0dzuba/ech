import { EmptyState } from "../ui/kit";

/** Показывается, когда сервер (403 admin_only) или роль в кабинете не пускают в админку. */
export function AdminOnlyNotice() {
  return (
    <EmptyState title="Раздел только для администраторов">У вашей учетной записи нет роли администратора платформы.</EmptyState>
  );
}
