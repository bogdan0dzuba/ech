// Проверка боевой сборки: в ней не должно быть демо-API и вымышленных данных.
// Запуск после `npm run build`: node scripts/check-bundle.mjs
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { transformSync } from "esbuild";
import { scriptHashes } from "../../site/lib/csp.mjs";
import vite from "../vite.config.ts";

const dir = new URL("../dist/assets/", import.meta.url).pathname;
// Код админки живет только в чанке AdminApp-*.js: в остальных файлах его быть не должно.
// Строки экрана «Ключи ИИ» тоже: они обязаны быть в чанке AdminApp и только в нем.
const keyScreen = [
  "Ключей пока нет", "Добавить и проверить", "хранится на сервере зашифрованным", "Показать модели шлюза",
  // «Команда» (админы и допуск регистрации)
  "Приглашения админов", "Права выданы. Человеку нужно войти заново", "Открывайте, когда готовы тексты согласия и оферты",
  // «Права» сотрудника (TeamRights.tsx)
  "Технический специалист",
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
// Белая страница (решение 1331): надпись загрузки стоит раньше стилей, в <head> стилей нет, файл стилей один.
const html = readFileSync(join(dir, "../index.html"), "utf8");
const styles = [...html.matchAll(/<link rel="stylesheet"/g)].map((m) => m.index);
const note = html.indexOf("Загружаем кабинет");
if (note < 0 || styles.length !== 1 || styles[0] < note) { console.error("dist/index.html: стили должны быть одним файлом после надписи «Загружаем кабинет» (stylesAfterRoot)"); process.exit(1); }
const css = readdirSync(dir).filter((x) => x.endsWith(".css"));
if (css.length !== 1) { console.error(`dist/assets: файлов стилей ${css.length}, нужен один (порядок стилей админки)`); process.exit(1); }
// Порядок правил: файл сборки обязан быть файлами из src/styles/all.ts подряд. Сборщик, нарезав код иначе, переставлял стили молча, и общий перебил бы экран.
const styleDir = new URL("../src/styles/", import.meta.url);
const order = readFileSync(new URL("all.ts", styleDir), "utf8");
const listed = [...order.matchAll(/^import "(.+)";$/gm)].map((m) => m[1]);
if (listed.length !== order.match(/^import/gm)?.length) { console.error('src/styles/all.ts: каждая строка импорта должна быть вида import "./файл.css"; без хвоста'); process.exit(1); }
const wanted = transformSync(listed.map((x) => readFileSync(new URL(x, styleDir), "utf8")).join("\n"), { loader: "css", minify: true, charset: "utf8", target: vite.build.target }).code.trim();
const built = readFileSync(join(dir, css[0]), "utf8").replace(/\/\*\$vite\$:\d+\*\/\s*$/, "").trim();
if (built !== wanted) {
  let at = 0;
  while (at < wanted.length && wanted[at] === built[at]) at++;
  console.error(`dist/assets/${css[0]}: порядок или состав стилей не как в src/styles/all.ts, первое отличие: «${built.slice(at, at + 60)}». Новый файл стилей впишите в этот список. Если список верен: @import, @charset, /*! и url() на файл рядом сверка не понимает`);
  process.exit(1);
}
// Политика содержимого страниц (Issue #637): csp.txt разрешает встроенный код именно этой страницы и адрес сервера из этого кода, без них кабинет не откроется.
const policy = existsSync(join(dir, "../csp.txt")) ? readFileSync(join(dir, "../csp.txt"), "utf8") : "";
const code = readdirSync(dir).filter((x) => x.endsWith(".js")).map((f) => readFileSync(join(dir, f), "utf8")).join("\n");
const api = /connect-src 'self' (https:\/\/[^\s;]+);/.exec(policy)?.[1];
if (!policy.includes(`script-src 'self' ${scriptHashes(html).join(" ")};`) || !api || !code.includes(api)) { console.error("dist/csp.txt: нет политики страниц, отпечатка кода или адреса сервера (scripts/csp.mjs)"); process.exit(1); }
console.log("боевая сборка чистая: демо-кода нет, админка в отдельном чанке");
