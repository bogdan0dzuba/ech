// Проверка боевой сборки: в ней не должно быть демо-API и вымышленных данных.
// Запуск после `npm run build`: node scripts/check-bundle.mjs
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

const dir = new URL("../dist/assets/", import.meta.url).pathname;
// Код админки живет только в чанке AdminApp-*.js: в остальных файлах его быть не должно.
// Строки экрана «Ключи ИИ» тоже: они обязаны быть в чанке AdminApp и только в нем.
const keyScreen = [
  "Ключей пока нет", "Добавить и проверить", "хранится на сервере зашифрованным", "Показать модели шлюза",
  // «Команда» (админы и допуск регистрации)
  "Приглашения админов", "Права выданы, действуют сразу", "Открывайте, когда готовы тексты согласия и оферты",
  // «Доступы» админов (полоса разделов)
  "Только у суперадмина, не выдается",
];
const adminMarkers = ["Раздел администратора", "audit_log", ...keyScreen];
const banned = ["echo-mock-state", "mock_google", "ventprom.example", "mock_login", "mock_reauth", "llm.gateway.example", "Демо-режим"];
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
const adminChunks = readdirSync(dir).filter((x) => x.startsWith("AdminApp-") && x.endsWith(".js"));
if (!adminChunks.length) { console.error("нет отдельного чанка AdminApp-*.js"); process.exit(1); }
const adminText = adminChunks.map((f) => readFileSync(join(dir, f), "utf8")).join("\n");
for (const m of keyScreen) if (!adminText.includes(m)) { console.error(`строки «${m}» нет в чанке AdminApp: экран админки потерян или проверка устарела`); process.exit(1); }
console.log("боевая сборка чистая: демо-кода нет, админка в отдельном чанке");
