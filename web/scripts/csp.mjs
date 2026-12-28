// Политика содержимого страниц кабинета: <сборка>/csp.txt, заголовком его отдает Caddy (ops/Caddyfile, Issue #637).
// Запуск после vite build: node scripts/csp.mjs dist
import { readFileSync, writeFileSync } from "node:fs";
import { policy, scriptHashes } from "../../site/lib/csp.mjs";

const dir = process.argv[2] ?? "dist";
// Тот же адрес сервера, что берет src/api/index.ts
const api = process.env.VITE_API_ORIGIN || /DEFAULT_API_ORIGIN = "([^"]+)"/.exec(readFileSync(new URL("../src/api/client.ts", import.meta.url), "utf8"))?.[1];
if (!api) throw new Error("не нашли адрес сервера (DEFAULT_API_ORIGIN) в src/api/client.ts");
writeFileSync(`${dir}/csp.txt`, policy({ hashes: scriptHashes(readFileSync(`${dir}/index.html`, "utf8"), `${dir}/index.html`), connect: [new URL(api).origin] }));
