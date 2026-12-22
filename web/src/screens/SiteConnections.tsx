import { useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { SiteConnection, SiteService } from "../api/types";
import { decodeHost } from "../domain";
import { errorText } from "../errors";
import { fmtDate } from "../ui/kit";
import { SERVICES, SERVICE_STATE } from "./siteNext";

const ITEMS: Record<SiteConnection["key"], { service: SiteService; name: string; detail?: (name: string) => string }> = {
  metrika: { service: "yandex", name: "Яндекс Метрика", detail: (n) => `счетчик ${n}` },
  webmaster: { service: "yandex", name: "Яндекс Вебмастер", detail: decodeHost },
  gsc: { service: "google", name: "Google Search Console", detail: decodeHost },
  ga4: { service: "google", name: "Google Analytics 4", detail: (n) => `ресурс ${n}` },
  site: { service: "site", name: "Публикация статей" },
  telegram: { service: "telegram", name: "Telegram-канал" },
  vk: { service: "vk", name: "Сообщество ВКонтакте" },
};
const KINDS: Record<string, string> = {
  wordpress: "WordPress", tilda: "Тильда", repo: "репозиторий сайта", blog: "блог на поддомене", manual: "статьи ставит человек",
};
const ACTION = { off: "Подключить", act: "Исправить", on: "Открыть", wait: "Открыть", unknown: "Открыть" } as const;

function detail(c: SiteConnection): string {
  if (c.kind) return KINDS[c.kind] ?? "";
  return c.name ? ITEMS[c.key].detail?.(c.name) ?? c.name : "";
}

function status(c: SiteConnection): string {
  if (c.optional && c.state === "off") return "не подключено, необязательно";
  if (c.state !== "on") return SERVICE_STATE[c.state].text;
  if (c.note === "no_visits") return "посещений пока не видно";
  if (!c.checked_at) return SERVICE_STATE.on.text;
  if (c.note === "stale") return `данные не обновлялись с ${fmtDate(c.checked_at)}`;
  return `${c.checked === "data" ? "данные получены" : "проверено"} ${fmtDate(c.checked_at)}`;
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

  const rows = items?.filter((c) => shown(ITEMS[c.key].service));
  return (
    <section className="site-report stack" aria-label={`Подключения ${host}`}>
      {!rows && !error && <p role="status">Загружаем подключения…</p>}
      {error && <div className="err" role="alert">{error}</div>}
      {rows && <ul className="site-links">
        {rows.map((c) => (
          <li key={c.key} className={`svc-${c.state}`}>
            <span className="site-link-mark" aria-hidden="true">{SERVICE_STATE[c.state].mark}</span>
            <b>{ITEMS[c.key].name}</b>
            <span>{detail(c)}</span>
            <small>{status(c)}</small>
            {canAct && <button type="button" className={`btn sm${(c.state === "off" && !c.optional) || c.state === "act" ? "" : " ghost"}`} disabled={busy}
              aria-label={`${ACTION[c.state]}: ${ITEMS[c.key].name}`}
              onClick={() => onOpen(SERVICES.find((s) => s.key === ITEMS[c.key].service)!.to)}>{ACTION[c.state]}</button>}
          </li>
        ))}
      </ul>}
      <div className="row"><button type="button" className="btn ghost sm" onClick={onClose}>Закрыть</button></div>
    </section>
  );
}
