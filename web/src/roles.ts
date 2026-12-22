import type { Me } from "./api/types";

/** Подключение, отключение и сайт меняет только владелец клиента (сервер отвечает 403 owner_only). Это удобство интерфейса. */
export const isOwner = (me: Me) => me.membership_role === "owner";

/** Раздел админки открыт пользователю: суперадмин видит все, админ только открытые ему, клиент ничего. Это удобство интерфейса, решает сервер. */
export const hasSection = (me: Me, section: string) => me.platform_role === "super_admin" || (me.platform_role === "admin" && me.admin_sections.includes(section));

/**
 * Наша команда: админ, суперадмин и режим поддержки. Служебные списки, советы и инструменты показываем только ей
 * (клиенту нужны подключение, статьи, соцсети и результат). Это удобство интерфейса, права решает сервер.
 */
export const isTeam = (me: Me) => me.platform_role !== "client" || Boolean(me.support);
