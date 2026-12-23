// Инструкция клиенту «Как подключить сайт»: готовая страница на echo-ai.tech, одна на тип сайта. Сами
// страницы в site/lib/connect-guide.mjs, адреса сверяет app/tests/test_connect_guide.py. Под клиента ничего не создается.
import type { SiteSetupChannel } from "./api/types";
import { SITE_URL } from "./brand";

export type GuideKind = "wordpress" | "tilda" | "drugoy";

/** Тип сайта называет сервер (`channel_of`): движок из настроек или из последней проверки сайта. Нет ответа: общая. */
export const guideKind = (channel: SiteSetupChannel | null): GuideKind => (channel === "wordpress" || channel === "tilda" ? channel : "drugoy");

export const connectGuideUrl = (channel: SiteSetupChannel | null): string => `${SITE_URL}/podklyuchenie/${guideKind(channel)}/`;

const NAMES: Partial<Record<SiteSetupChannel, string>> = {
  wordpress: "Сайт на WordPress",
  tilda: "Сайт на Тильде",
  bitrix: "Сайт на Битриксе",
  static: "Сайт собран из файлов",
  repo: "Сайт из репозитория GitHub",
};
/** Слова для карточки. null: сервер назвал «другое» или сайт не узнали, снаружи это не различить. */
export const siteKindText = (channel: SiteSetupChannel | null): string | null => (channel && NAMES[channel]) || null;
