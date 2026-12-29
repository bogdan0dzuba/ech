import { channelName } from "./ListTools";

/** Имя канала. Дзен повторяет пост Telegram, поэтому назван вместе с ним: текст у них один. */
export const channelLabel = (c: { channel: string; to_dzen?: boolean }) => channelName(c.channel) + (c.to_dzen ? " и Дзен" : "");
