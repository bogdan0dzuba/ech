import type { Me } from "./api/types";

/** Подключение, отключение и сайт меняет только владелец клиента (сервер отвечает 403 owner_only). Это удобство интерфейса. */
export const isOwner = (me: Me) => me.membership_role === "owner";

/** Раздел админки открыт пользователю: суперадмин видит все, админ только открытые ему, клиент ничего. Это удобство интерфейса, решает сервер. */
export const hasSection = (me: Me, section: string) => me.platform_role === "super_admin" || (me.platform_role === "admin" && me.admin_sections.includes(section));

/** Назначить клиенту тариф, продлить, приостановить и снять его; своя цена и тариф в приглашении. */
export const canSetPlan = (me: Me) => hasSection(me, "finance") || hasSection(me, "service_packages");

/** Менять список тарифов: добавить, поправить цену и условия, убрать в архив. */
export const canEditTariffs = (me: Me) => hasSection(me, "finance") || hasSection(me, "tariffs");

/**
 * Наша команда: админ, суперадмин и режим поддержки. Служебные списки, советы и инструменты показываем только ей
 * (клиенту нужны подключение, статьи, соцсети и результат). В кабинете клиента, открытом на просмотр, сотрудник видит то же, что клиент. Это удобство интерфейса, права решает сервер.
 */
export const isTeam = (me: Me) => (me.platform_role !== "client" && !me.view_only) || Boolean(me.support);

/** Почему в чужом кабинете нет чисел Google: так обещает политика конфиденциальности. */
export const GOOGLE_HIDDEN = "Числа Google видит только тот, кто ведет сайт.";

/** Кабинет клиента открыт на чтение: режим поддержки или просмотр сотрудником (решение 1666). Кнопок изменения нет, запись отклонит и сервер. */
export const readOnly = (me: Me) => Boolean(me.support) || me.view_only === true;
