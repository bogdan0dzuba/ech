import { useEffect } from "react";
import { useSessionOptional } from "../auth/session";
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
/** Доступы из /api/me могли устареть: суперадмин открыл раздел, пока экран был открыт. Поэтому при показе
 * уведомления сессия перечитывается один раз; открытый раздел сразу заменит уведомление. */
export function SectionClosedNotice() {
  const refreshQuiet = useSessionOptional()?.refreshQuiet;
  useEffect(() => {
    if (refreshQuiet) void refreshQuiet();
  }, [refreshQuiet]);
  return <EmptyState title="Раздел закрыт">Суперадмин не открыл вам этот раздел. Попросите доступ у владельца.</EmptyState>;
}

/** Разделы админу открыты, но их экранов в кабинете еще нет (например, «Клиенты» и «Статьи» админки). */
export function SectionsPendingNotice() {
  return <EmptyState title="Экраны разделов готовятся">Суперадмин открыл вам разделы, но их экранов в админке пока нет. Работа с клиентами идет в их кабинетах.</EmptyState>;
}
