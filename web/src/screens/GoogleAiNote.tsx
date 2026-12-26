import { useApi } from "../api/context";
import { useMe } from "../auth/session";
import { google } from "../google";
import { useAsync } from "../ui/kit";
import { isStaff } from "./nextStep";

/** 28 дней периода и 3 дня, на которые отстает Search Console. */
const FRESH_DAYS = 31;

/** Настройки ресурса в Search Console: там же лежит допуск сайта в ответы ИИ. */
export const gscSettingsUrl = (site: string) => `https://search.google.com/search-console/settings?resource_id=${encodeURIComponent(site)}`;

/**
 * Сотруднику: сайт может быть исключен из ответов ИИ Google в настройках Search Console (docs/SITE-SETUP.md, раздел 10).
 * API этой настройки не отдает, поэтому просим посмотреть глазами. Есть свежие показы в ответах ИИ: сайт допущен, строки нет.
 */
export function GoogleAiNote() {
  const api = useApi();
  const me = useMe();
  const site = me.site?.gsc_site_url;
  const on = isStaff(me) && Boolean(site) && google(me)?.status === "connected"; // сломанный доступ чинят раньше, об этом говорит сама строка Google
  const q = useAsync(async () => (on ? await api.getMetricPeriods("google_genai", "28") : null), [api, on, site, me.client.id]);
  if (!on || !site || q.status === "loading") return null;
  // Окно сервера кончается последним днем с ответом Google: показы кончились, и оно застывает на старых днях. Берем только свежие.
  const from = new Date(Date.now() - FRESH_DAYS * 86_400_000).toISOString().slice(0, 10);
  const data = q.status === "ready" ? q.data : null;
  const days = (data?.days ?? []).filter((d) => d.day >= from);
  if (days.some((d) => (d.values?.impressions ?? 0) > 0)) return null;
  // Сбой или еще не собирали: про показы молчим, посмотреть настройку все равно стоит.
  const none = data?.reason === "google_no_rows" || days.some((d) => d.state !== "missing");
  return (
    <div className="cx-body" data-note="google-ai">
      <p className="small muted">
        {none && "Показов в ответах ИИ Google пока не видно. "}
        Проверьте в <a href={gscSettingsUrl(site)} target="_blank" rel="noopener noreferrer">настройках Search Console</a> (Search generative AI), что сайт не исключен. Обычно он включен. Нет туда доступа: попросите клиента.
      </p>
    </div>
  );
}
