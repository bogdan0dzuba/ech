import type { Engine } from "./api/types";

// Идентификаторы инструкций подключения (docs/CABINET.md, раздел 5). Тексты лежат в src/guides/*
// (отдельная задача), экраны только ссылаются на /guides/<id>.
export const GUIDE = {
  metrikaCreate: "metrika-create",
  webmasterVerify: "webmaster-verify",
  accessWordpress: "access-wordpress",
  accessTilda: "access-tilda",
  accessBitrix: "access-bitrix",
  yandexOtherAccount: "yandex-other-account",
  yandexRevoke: "yandex-revoke",
} as const;

export const guideUrl = (id: string) => `/guides/${id}`;

export const ENGINE_LABEL: Record<Engine, string> = {
  wordpress: "WordPress",
  tilda: "Тильда",
  bitrix: "Битрикс",
  other: "Другое",
  unknown: "Не знаю",
};

/** Инструкция доступа под движок сайта. Для «другого» и «не знаю» инструкции нет: клиент пишет нам. */
export function accessGuideFor(engine: Engine): string | null {
  switch (engine) {
    case "wordpress":
      return GUIDE.accessWordpress;
    case "tilda":
      return GUIDE.accessTilda;
    case "bitrix":
      return GUIDE.accessBitrix;
    default:
      return null;
  }
}
