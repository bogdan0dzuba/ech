// Инструкция клиенту «Как подключить сайт»: готовая страница на echo-ai.tech, одна на тип сайта. Сами
// страницы в site/lib/connect-guide.mjs, адреса сверяет app/tests/test_connect_guide.py. Под клиента ничего не создается.
import type { Engine, SiteSetupChannel } from "./api/types";
import { SITE_URL } from "./brand";

export type GuideKind = "wordpress" | "tilda" | "drugoy";

/** Тип сайта называет сервер (`channel_of`): движок из настроек или из последней проверки сайта. Нет ответа: общая. */
export const guideKind = (channel: SiteSetupChannel | null): GuideKind => (channel === "wordpress" || channel === "tilda" ? channel : "drugoy");

/** Настройку сайта прочитать не вышло: берем движок, сохраненный у сайта. */
export const engineChannel = (engine: Engine): SiteSetupChannel | null => (engine === "unknown" ? null : engine);

export const connectGuideUrl = (channel: SiteSetupChannel | null): string => `${SITE_URL}/podklyuchenie/${guideKind(channel)}/`;

const NAMES: Partial<Record<SiteSetupChannel, string>> = {
  wordpress: "Сайт на WordPress",
  tilda: "Сайт на Тильде",
  bitrix: "Сайт на Битриксе",
  static: "Сайт собран из файлов",
  repo: "Сайт из репозитория GitHub",
};
/** Слова для карточки. null: на чем сделан сайт, неизвестно. «Другое» у сервера бывает и у неузнанного сайта: верим, только если его выбрал человек. */
export const siteKindText = (channel: SiteSetupChannel | null, engine: Engine): string | null =>
  (channel && NAMES[channel]) || (engine === "other" ? "Сайт на другом движке" : null);
