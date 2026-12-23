import { ApiRequestError, type Site, type SiteExpected } from "./api/types";

/**
 * Что показывает экран: сервер сверит и не даст старому окну затереть сохраненное в другом. Сайт Вебмастера наша настройка
 * записывает и сама, поэтому действие, которое его не меняет, не передает его ни в запросе, ни здесь (expectedButHost).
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

/** Сайт с тех пор изменили: экран пора перечитать. */
export const isSiteChanged = (e: unknown): boolean => e instanceof ApiRequestError && e.code === "site_changed" && e.status === 409;
