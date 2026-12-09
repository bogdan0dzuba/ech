// Проверка боевой сборки: в ней не должно быть демо-API и вымышленных данных.
// Запуск после `npm run build`: node scripts/check-bundle.mjs
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

const dir = new URL("../dist/assets/", import.meta.url).pathname;
const banned = ["echo-mock-state", "ventprom.example", "mock_login", "mock_reauth", "llm.gateway.example", "Демо-режим"];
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

// Код админки (экран «Ключи ИИ») грузится отдельным чанком: клиент без роли его не скачивает.
// Основной бандл = скрипты и modulepreload из index.html. Строки экрана должны быть в другом чанке и только в нем.
const adminStrings = ["Ключей пока нет", "Добавить и проверить", "хранится на сервере зашифрованным", "Модель есть в списке шлюза"];
const html = readFileSync(new URL("../dist/index.html", import.meta.url), "utf8");
const eager = new Set(
  [...html.matchAll(/<(?:script|link)\b[^>]*?\b(?:src|href)="([^"]+\.js)"[^>]*>/g)].map((m) => m[1].split("/").pop()),
);
if (eager.size === 0) {
  console.error("dist/index.html: не нашли основной скрипт, проверку админки выполнить нельзя");
  bad++;
}
const jsFiles = readdirSync(dir).filter((x) => x.endsWith(".js"));
for (const str of adminStrings) {
  const where = jsFiles.filter((f) => readFileSync(join(dir, f), "utf8").includes(str));
  const inMain = where.filter((f) => eager.has(f));
  if (inMain.length) {
    console.error(`основной бандл (${inMain.join(", ")}): найдена строка админки «${str}», код админки должен быть отдельным чанком`);
    bad++;
  } else if (where.length === 0) {
    console.error(`строка админки «${str}» не найдена ни в одном чанке: проверка устарела или экран потерян`);
    bad++;
  }
}
if (bad) process.exit(1);
console.log("боевая сборка чистая: демо-кода и демо-данных нет, код админки в отдельном чанке");
