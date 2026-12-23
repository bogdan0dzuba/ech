import { ApiRequestError, type GoogleSiteInput, type Site, type SiteExpected } from "./api/types";

/**
 * Что показывает экран: сервер сверит и не даст старому окну затереть сохраненное в другом. Сайт Вебмастера наша настройка
 * записывает и сама, поэтому действие, которое его не меняет, не передает его ни в запросе, ни здесь (expectedButHost).
 * Счетчик тоже: выбор движка его не касается (expectedEngine).
 */
export const expectedSite = (site: Site | null | undefined): SiteExpected => ({
  url: site?.url ?? null,
  engine: site?.engine ?? null,
  metrika_counter_id: site?.metrika_counter_id ?? null,
  webmaster_host_id: site?.webmaster_host_id ?? null,
});

export const expectedButHost = (site: Site | null | undefined): SiteExpected => {
  const { url, engine, metrika_counter_id } = expectedSite(site);
  return { url, engine, metrika_counter_id };
};

export const expectedEngine = (site: Site | null | undefined): SiteExpected => {
  const { url, engine } = expectedSite(site);
  return { url, engine };
};

/** Для выбора Google: адрес сайта и только те поля, которые меняем. Выбор другого сервиса сменился: не помеха. */
export const expectedGoogle = (site: Site | null | undefined, fields: string[]): NonNullable<GoogleSiteInput["expected"]> => ({
  url: site?.url ?? null,
  ...(fields.includes("gsc_site_url") ? { gsc_site_url: site?.gsc_site_url ?? null } : {}),
  ...(fields.includes("ga4_property_id") ? { ga4_property_id: site?.ga4_property_id ?? null } : {}),
});

/** Сайт с тех пор изменили: экран пора перечитать. */
export const isSiteChanged = (e: unknown): boolean => e instanceof ApiRequestError && e.code === "site_changed" && e.status === 409;

/** Показанного подключения больше нет: его заменили (connection_changed) или уже отключили (not_connected). Пора перечитать. */
export const isConnectionChanged = (e: unknown): boolean => e instanceof ApiRequestError && (e.code === "connection_changed" || e.code === "not_connected") && e.status === 409;

/** Текст connection_changed. */
export const CONNECTION_CHANGED = "Подключение заменили в другом окне. Мы ничего не отключили: проверьте, что подключено сейчас, и повторите.";
/** Возврат из Яндекса или Google по попытке, начатой раньше отключения или более нового подключения. */
export const CONNECT_SUPERSEDED = "Пока вы подтверждали доступ, подключение изменили в другом окне. Мы оставили все как есть: посмотрите, что подключено сейчас, и при необходимости подключите заново.";
