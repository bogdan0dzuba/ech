// Проверка боевой сборки: в ней не должно быть демо-API и вымышленных данных.
// Запуск после `npm run build`: node scripts/check-bundle.mjs
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

const dir = new URL("../dist/assets/", import.meta.url).pathname;
// Код админки живет только в чанке AdminApp-*.js: в остальных файлах его быть не должно.
const adminMarkers = ["Раздел администратора", "audit_log"];
const banned = ["echo-mock-state", "ventprom.example", "mock_login", "Демо-режим"];
import { existsSync } from "node:fs";
if (!existsSync(dir)) {
  console.error("Нет dist/assets: сначала выполните npm run build");
  process.exit(1);
}
let bad = 0;
for (const f of readdirSync(dir).filter((x) => x.endsWith(".js"))) {
  const text = readFileSync(join(dir, f), "utf8");
  if (!f.startsWith("AdminApp-")) for (const m of adminMarkers) if (text.includes(m)) { console.error(`dist/assets/${f}: код админки вне чанка AdminApp («${m}»)`); bad++; }
  for (const b of banned) if (text.includes(b)) { console.error(`dist/assets/${f}: найдено «${b}»`); bad++; }
}
if (bad) process.exit(1);
if (!readdirSync(dir).some((x) => x.startsWith("AdminApp-"))) { console.error("нет отдельного чанка AdminApp-*.js"); process.exit(1); }
console.log("боевая сборка чистая: демо-кода нет, админка в отдельном чанке");
