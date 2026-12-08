import type { Me } from "./api/types";

/** Подключение, отключение и сайт меняет только владелец клиента (сервер отвечает 403 owner_only). Это удобство интерфейса. */
export const isOwner = (me: Me) => me.membership_role === "owner";
