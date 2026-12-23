import { useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { SiteConnection, SiteService } from "../api/types";
import { decodeHost } from "../domain";
import { errorText } from "../errors";
import { fmtDate } from "../ui/kit";
import { SERVICES, SERVICE_STATE } from "./siteNext";
import "./SiteConnections.css";

const ITEMS: Record<SiteConnection["key"], { service: SiteService | null; name: string; to?: string; detail?: (name: string) => string }> = {
  metrika: { service: "yandex", name: "Яндекс Метрика", detail: (n) => `счетчик ${n}` },
  webmaster: { service: "yandex", name: "Яндекс Вебмастер", detail: decodeHost },
  gsc: { service: "google", name: "Google Search Console", detail: decodeHost },
  ga4: { service: "google", name: "Google Analytics 4", detail: (n) => `ресурс ${n}` },
  site: { service: "site", name: "Публикация статей" },
  telegram: { service: "telegram", name: "Telegram-канал" },
  vk: { service: "vk", name: "Сообщество ВКонтакте" },
  notify: { service: null, name: "Уведомления в Telegram", to: "/notifications" },
};
const KINDS: Record<string, string> = {
  wordpress: "WordPress", tilda: "Тильда", repo: "репозиторий сайта", blog: "блог на поддомене", manual: "статьи ставит человек",
};
const ACTION = { off: "Подключить", act: "Исправить", on: "Открыть", wait: "Открыть", unknown: "Открыть" } as const;

function detail(c: SiteConnection): string {
  if (c.kind) return KINDS[c.kind] ?? "";
  return c.name ? ITEMS[c.key].detail?.(c.name) ?? c.name : "";
}

/** Строки, которые этому человеку показываем: у пункта без сервиса отбор не нужен. */
export function shownRows(items: SiteConnection[], shown: (key: SiteService) => boolean): SiteConnection[] {
  return items.filter((c) => { const s = ITEMS[c.key].service; return s === null || shown(s); });
}

/** Раздел, куда статьи ставит человек: настроен, но не подключен, галочки у него нет (решения 804 и 809). */
export const byHand = (c: SiteConnection) => c.key === "site" && c.kind === "manual" && c.state === "on";

/** Адрес коротко: без схемы и хвостовой черты. */
function short(url: string): string {
  const u = new URL(url), path = u.pathname.replace(/\/$/, "");
  try { return decodeHost(u.host) + decodeURI(path); } catch { return decodeHost(u.host) + path; }
}

function status(c: SiteConnection): string {
  if (c.optional && c.state === "off") return "не подключено, необязательно";
  if (c.note === "silent") return "сообщения не приходят";
  if (c.state !== "on") return SERVICE_STATE[c.state].text;
  if (c.autopost === false) return "анонсы выключены";
  if (c.note === "no_visits") return "посещений пока не видно";
  if (byHand(c)) return "настроено";
  if (c.key === "site") return "подключено"; // выпускаются ли статьи сейчас, говорит «Выпуск статей», а не эта строка
  if (!c.checked_at) return SERVICE_STATE.on.text;
  if (c.note === "stale") return `данные не обновлялись с ${fmtDate(c.checked_at)}`;
  return `${c.checked === "data" ? "данные получены" : "проверено"} ${fmtDate(c.checked_at)}`;
}

/** Строки подключений со ссылками туда, где читают статьи и анонсы: «Мои сайты» и обзор сайта. */
export function ConnectionRows({ rows, canAct, busy, onOpen }: { rows: SiteConnection[]; canAct: boolean; busy: boolean; onOpen: (to: string) => void }) {
  return (
    <ul className="site-links">
      {rows.map((c) => {
        const item = ITEMS[c.key], text = detail(c), address = c.url && (c.kind ? short(c.url) : text || short(c.url));
        const mark = c.state === "on" && c.autopost === false ? "act" : c.state; // анонсы не уходят: галочки «готово» нет
        return (
          <li key={c.key} className={byHand(c) ? "svc-hand" : `svc-${mark}`}>
            <span className="site-link-mark" aria-hidden="true">{byHand(c) ? "·" : SERVICE_STATE[mark].mark}</span>
            <b>{item.name}</b>
            <span>{c.url ? <a href={c.url} target="_blank" rel="noreferrer" aria-label={`${item.name}: ${address}, в новой вкладке`}>{address}</a> : text}{c.url && c.kind && text ? `, ${text}` : ""}</span>
            <small>{status(c)}</small>
            {canAct && <button type="button" className={`btn sm${(c.state === "off" && !c.optional) || c.state === "act" ? "" : " ghost"}`} disabled={busy}
              aria-label={`${ACTION[c.state]}: ${item.name}`}
              onClick={() => onOpen(item.to ?? SERVICES.find((s) => s.key === item.service)!.to)}>{ACTION[c.state]}</button>}
          </li>
        );
      })}
    </ul>
  );
}

/** Что именно подключено на сайте: раскрывается в строке списка, вкладка на сайт не переключается. */
export function SiteConnections({ projectId, host, shown, canAct, busy, onOpen, onClose }: {
  projectId: string; host: string; shown: (key: SiteService) => boolean; canAct: boolean; busy: boolean; onOpen: (to: string) => void; onClose: () => void;
}) {
  const api = useApi();
  const [items, setItems] = useState<SiteConnection[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    api.siteConnections(projectId).then((rows) => { if (active) setItems(rows); })
      .catch((e: unknown) => { if (active) setError(errorText(e)); });
    return () => { active = false; };
  }, [api, projectId]);

  const rows = items && shownRows(items, shown);
  return (
    <section className="site-report stack" aria-label={`Подключения ${host}`}>
      {!rows && !error && <p role="status">Загружаем подключения…</p>}
      {error && <div className="err" role="alert">{error}</div>}
      {rows && <ConnectionRows rows={rows} canAct={canAct} busy={busy} onOpen={onOpen} />}
      <div className="row"><button type="button" className="btn ghost sm" onClick={onClose}>Закрыть</button></div>
    </section>
  );
}
