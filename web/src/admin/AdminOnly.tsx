import { EmptyState } from "../ui/kit";

/** Показывается, когда сервер (403 admin_only) или роль в кабинете не пускают в админку. */
export function AdminOnlyNotice() {
  return (
    <EmptyState title="Раздел только для администраторов">У вашей учетной записи нет роли администратора платформы.</EmptyState>
  );
}

/** Показывается, когда раздел доступен только суперадмину (роль в кабинете или 403 super_admin_only от сервера). */
export function SuperAdminOnlyNotice() {
  return <EmptyState title="Раздел только для суперадмина">Менять админов и регистрацию может только владелец платформы.</EmptyState>;
}

/** Показывается админу, когда суперадмин не открыл ему раздел (или сервер ответил 403 section_closed). */
export function SectionClosedNotice() {
  return <EmptyState title="Раздел закрыт">Суперадмин не открыл вам этот раздел. Попросите доступ у владельца.</EmptyState>;
}
