import { useNavigate } from "react-router-dom";
import { useApi } from "../../api/context";
import type { SiteService } from "../../api/types";
import { useMe } from "../../auth/session";
import { googleVisible } from "../../google";
import { isOwner } from "../../roles";
import { Section } from "../../ui/Hint";
import { byHand, ConnectionRows, shownRows } from "../SiteConnections";
import { BlockError, useBlock } from "./block";

/** Аналитика здесь не повторяется: ее показывают числа обзора и сводка подключений (Issue #568). */
const PLACES = ["site", "telegram", "vk", "notify"];

/** «Куда выходят статьи» на обзоре: ссылки на сайт и каналы, их состояние. Строки те же, что в «Мои сайты». */
export function SiteLinks() {
  const me = useMe();
  const api = useApi();
  const nav = useNavigate();
  // список живет на маршруте аккаунта: в режиме поддержки он закрыт
  const q = useBlock(() => api.siteConnections(me.client.id), [api, me.client.id], !me.support);
  if (q.status === "off" || q.status === "loading") return null;
  const items = q.status === "ready" ? q.data : [];
  const used = (keys: string[]) => items.some((c) => keys.includes(c.key) && c.state !== "off");
  // Пока не подключена ни одна площадка и чат уведомлений не сломан, раздел повторял бы «Нужно от вас» (Issue #1206)
  if (q.status === "ready" && !used(["site", "telegram", "vk"]) && !items.some((c) => c.key === "notify" && c.state === "act")) return null;
  // Как в «Мои сайты»: ВКонтакте пока подключает команда, Google включает сервер
  const shown = (key: SiteService) =>
    key === "vk" ? me.platform_role !== "client" || used(["vk"]) : key !== "google" || googleVisible(me) || used(["gsc", "ga4"]);
  const rows = shownRows(items, shown);
  // «Все подключено» говорит обо всем сайте, вместе с аналитикой; канал без разрешения на анонсы и ручной раздел (решения 804 и 809) не подключены
  const all = rows.length > 0 && rows.every((c) => c.optional || (c.state === "on" && c.autopost !== false && !byHand(c)));
  return (
    <Section title="Куда выходят статьи" aside={all && <span className="small muted">Все подключено</span>}>
      {q.status === "error" ? <BlockError what="не удалось загрузить подключения" onRetry={q.retry} />
        : <ConnectionRows rows={rows.filter((c) => PLACES.includes(c.key))} canAct={isOwner(me)} busy={false} onOpen={nav} />}
    </Section>
  );
}
