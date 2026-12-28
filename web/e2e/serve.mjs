// Сервер для сквозной проверки: готовая сборка (npm run build:mock) с политикой содержимого страниц из ее csp.txt.
// Нарушение политики браузер пишет в консоль ошибкой, а run.mjs от ошибок в консоли падает: так проверяются все экраны.
// Политика здесь действует, а не только сообщает о нарушениях, поэтому запрещенное ломает и сам сценарий.
// Запуск: node e2e/serve.mjs [каталог сборки]; адрес http://127.0.0.1:5174
import { createServer } from "node:http";
import { readFileSync } from "node:fs";
import { extname, join, normalize, resolve } from "node:path";

const root = resolve(process.argv[2] ?? "dist-mock");
const port = Number(process.env.PORT ?? 5174);
const policy = readFileSync(join(root, "csp.txt"), "utf8");
const TYPES = { ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon", ".woff2": "font/woff2", ".webmanifest": "application/manifest+json", ".txt": "text/plain" };

createServer((req, res) => {
  const path = normalize(decodeURIComponent(new URL(req.url, "http://x").pathname));
  const send = (status, file) => {
    const body = readFileSync(join(root, file));
    res.writeHead(status, { "Content-Type": TYPES[extname(file)] ?? "application/octet-stream", "Content-Security-Policy": policy, "Cache-Control": "no-cache" });
    res.end(body);
  };
  try {
    send(200, path);
  } catch {
    // Как в ops/Caddyfile: файла сборки нет, ответ 404; остальные адреса это экраны кабинета
    if (path.startsWith("/assets/")) { res.writeHead(404); res.end(); } else send(200, "index.html");
  }
}).listen(port, "127.0.0.1", () => console.log(`сборка ${root} с политикой страниц: http://127.0.0.1:${port}`));
