// Обновления поиска (Google, Яндекс) из справочника /obnovleniya/ в виде короткого списка для кабинета (Issue #453):
// экран «Вышедшие материалы» отмечает обновления, попавшие в периоды статьи. Источник один: content/echo-ai/updates/records
// (решение 63). Берутся только опубликованные записи площадок google и yandex и только поля, нужные экрану.
// Запуск: из npm run build (файл src/generated/search-updates.json лежит в репозитории, чтобы тесты и dev работали без
// справочника); нет каталога справочника, прежний файл остается.
import { readdirSync, readFileSync, writeFileSync, existsSync, mkdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const records = resolve(here, "..", "..", "content", "echo-ai", "updates", "records");
const out = resolve(here, "..", "src", "generated", "search-updates.json");
const PLATFORMS = ["google", "yandex"];

/** Анонс без запуска и событие только для части людей выдачу для всех не меняли (как search_updates.ranking_updates). */
export const forEveryone = (r) => r.status !== "announced" && r.status !== "limited" && r.scope !== "opt_in";

export function collect(dir) {
  const list = [];
  for (const platform of PLATFORMS) {
    const base = join(dir, platform);
    if (!existsSync(base)) continue;
    for (const name of readdirSync(base).filter((n) => n.endsWith(".json")).sort()) {
      let r;
      try { r = JSON.parse(readFileSync(join(base, name), "utf8")); } catch { console.warn(`пропущена запись ${platform}/${name}: не разобран JSON`); continue; }
      if (r.editorial_status !== "published" || r.platform !== platform) continue;
      if (!forEveryone(r)) continue;
      if (!/^\d{4}-\d{2}-\d{2}$/.test(r.event_date)) continue;
      const end = /^\d{4}-\d{2}-\d{2}$/.test(r.end_date ?? "") && r.end_date >= r.event_date ? r.end_date : r.event_date;
      list.push({ id: r.id, platform, title: r.title, from: r.event_date, to: end, importance: r.importance });
    }
  }
  list.sort((a, b) => a.from.localeCompare(b.from) || a.id.localeCompare(b.id));
  return list;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  if (!existsSync(records)) {
    console.log("справочник обновлений не найден, прежний список остается");
  } else {
    mkdirSync(dirname(out), { recursive: true });
    const list = collect(records);
    writeFileSync(out, JSON.stringify(list, null, 1) + "\n");
    console.log(`обновлений поиска для кабинета: ${list.length}`);
  }
}
