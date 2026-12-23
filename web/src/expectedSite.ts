import { ApiRequestError, type Site, type SiteExpected } from "./api/types";

/** Что показывает экран: сервер сверит и не даст старому окну затереть сохраненное в другом. */
export const expectedSite = (site: Site | null | undefined): SiteExpected => ({
  url: site?.url ?? null,
  engine: site?.engine ?? null,
  metrika_counter_id: site?.metrika_counter_id ?? null,
  webmaster_host_id: site?.webmaster_host_id ?? null,
});

/** Сайт изменили в другом окне: экран пора перечитать. */
export const isSiteChanged = (e: unknown): boolean => e instanceof ApiRequestError && e.code === "site_changed" && e.status === 409;
