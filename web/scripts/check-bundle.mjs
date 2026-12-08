// Проверка боевой сборки: в ней не должно быть демо-API и вымышленных данных.
// Запуск после `npm run build`: node scripts/check-bundle.mjs
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

const dir = new URL("../dist/assets/", import.meta.url).pathname;
const banned = ["echo-mock-state", "ventprom.example", "mock_login", "Демо-режим"];
import { existsSync } from "node:fs";
if (!existsSync(dir)) {
  console.error("Нет dist/assets: сначала выполните npm run build");
  process.exit(1);
}
let bad = 0;
for (const f of readdirSync(dir).filter((x) => x.endsWith(".js"))) {
  const text = readFileSync(join(dir, f), "utf8");
  for (const b of banned) if (text.includes(b)) { console.error(`dist/assets/${f}: найдено «${b}»`); bad++; }
}
if (bad) process.exit(1);
console.log("боевая сборка чистая: демо-кода и демо-данных нет");
