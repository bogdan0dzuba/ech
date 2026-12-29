import { useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { SiteConnection, SiteService } from "../api/types";
import { decodeHost } from "../domain";
import { errorText } from "../errors";
import { fmtDate } from "../ui/kit";
import { SERVICES } from "./siteNext";
import "./SiteConnections.css";

const ITEMS: Record<SiteConnection["key"], { service: SiteService | null; name: string; to?: string; detail?: (name: string) => string }> = {
  metrika: { service: "yandex", name: "Яндекс Метрика", detail: (n) => `счетчик ${n}` },
  webmaster: { service: "yandex", name: "Яндекс Вебмастер", detail: decodeHost },
  gsc: { service: "google", name: "Google Search Console", detail: decodeHost },
  ga4: { service: "google", name: "Google Analytics 4", detail: (n) => `ресурс ${n}` },
  site: { service: "site", name: "Публикация статей" },
  telegram: { service: "telegram", name: "Telegram-канал" },
  vk: { service: "vk", name: "Сообщество ВКонтакте" },
  threads: { service: null, name: "Профиль Threads", to: "/connect#threads" },
  dzen: { service: null, name: "Дзен", to: "/connect#dzen" },
  notify: { service: null, name: "Уведомления в Telegram", to: "/notifications" },
};
const KINDS: Record<string, string> = {
  wordpress: "WordPress", tilda: "Тильда", repo: "репозиторий сайта", blog: "блог на поддомене", manual: "статьи ставит человек",
};
/** Что Дзен ждет от клиента: те же три случая, что в сводке Telegram (dzen_setup.news). */
const DZEN: Record<string, string> = {
  dzen_tag: "метатег стоит на сайте, нажмите «Проверить» в Студии Дзена",
  dzen_ready: "лента готова, можно подать заявку",
  dzen_down: "лента на сайте не открывается больше суток",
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

/** То, чего не говорит метка. */
function extra(c: SiteConnection): string {
  if (c.optional && c.state === "off") return "необязательно";
  if (c.note === "silent") return "сообщения не приходят";
  if (c.note && Object.hasOwn(DZEN, c.note)) return DZEN[c.note];
  if (c.state !== "on" || c.autopost === false) return "";
  if (c.note === "no_visits") return "посещений пока не видно";
  // выпускаются ли статьи сейчас, говорит «Выпуск статей», а не эта строка
  if (c.key === "site" || !c.checked_at) return "";
  if (c.note === "stale") return `данные не обновлялись с ${fmtDate(c.checked_at)}`;
  return `${c.checked === "data" ? "данные получены" : "проверено"} ${fmtDate(c.checked_at)}`;
}

/** Метка строки теми же словами, что на «Подключениях» (hide: на телефоне ее заменяет галочка); подробность (когда проверено, чего не хватает) стоит в пояснении. */
function mark(c: SiteConnection): { icon: string; tone: string; label: string; hide?: string } {
  if (byHand(c)) return { icon: "", tone: "", label: "Настроено" };
  if (c.state === "on" && c.autopost === false) return { icon: "!", tone: "warn", label: "На паузе" };
  // перенос постов в Дзен идет без нас, поэтому «Подключено» не говорим
  if (c.key === "dzen" && c.state === "on") return { icon: "✓", tone: "ok", label: "Адрес указан" };
  switch (c.state) {
    case "on": return { icon: "✓", tone: "ok", label: "Подключено", hide: " st-connected" };
    case "act": return { icon: "!", tone: "warn", label: "Нужно действие" };
    case "off": return { icon: "", tone: "", label: "Не подключено", hide: " st-not_connected" };
    case "wait": return { icon: "", tone: "", label: "Ждем" };
    default: return { icon: "", tone: "", label: "Нет данных" };
  }
}

/** Строки подключений со ссылками туда, где читают статьи и анонсы: «Мои сайты» и обзор сайта. */
export function ConnectionRows({ rows, canAct, busy, onOpen }: { rows: SiteConnection[]; canAct: boolean; busy: boolean; onOpen: (to: string) => void }) {
  return (
    <ul className="list cx-list site-links">
      {rows.map((c) => {
        const item = ITEMS[c.key], text = detail(c), address = c.url && (c.kind ? short(c.url) : text || short(c.url));
        const m = mark(c), more = [c.url ? (c.kind ? text : "") : text, extra(c)].filter(Boolean).join(", ");
        return (
          <li key={c.key} className="cx-row" data-state={c.state}>
            <span className={`cx-ico ${m.tone}`} aria-hidden="true">{m.icon}</span>
            <b className="cx-name">{item.name}</b>
            <span className="cx-note">{c.url && <a href={c.url} target="_blank" rel="noreferrer" aria-label={`${item.name}: ${address}, в новой вкладке`}>{address}</a>}{(c.url && more ? ", " : "") + more}</span>
            <span className={`badge ${m.tone}${m.hide ?? ""}`}>{m.label}</span>
            <span className="cx-act">{canAct && <button type="button" className="cx-link" disabled={busy}
              aria-label={`${ACTION[c.state]}: ${item.name}`}
              onClick={() => onOpen(item.to ?? SERVICES.find((s) => s.key === item.service)!.to)}>{ACTION[c.state]}</button>}</span>
          </li>
        );
      })}
    </ul>
  );
}

/** Что именно подключено на сайте: раскрывается в строке списка, вкладка на сайт не переключается. */
export function SiteConnections({ projectId, host, shown, canAct, busy, onOpen, onClose }: {
  projectId: string; host: string; shown: (key: SiteService) => boolean; canAct: boolean; busy: boolean; onOpen: (to: string) => void; onClose?: () => void;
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
      {onClose && <div className="row"><button type="button" className="btn ghost sm" onClick={onClose}>Закрыть</button></div>}
    </section>
  );
}
