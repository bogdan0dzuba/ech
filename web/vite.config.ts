/// <reference types="vitest/config" />
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";

/**
 * Стили в <head> задерживают показ всей страницы: зависший файл стилей дает белый экран. Ставим их сразу после #root, и
 * надпись «Загружаем кабинет» видна всегда. Код кабинета по-прежнему ждет стилей, без оформления экраны не мелькают.
 * Стили одним файлом (cssCodeSplit): отдельный файл админки Vite дописывает в <head>, то есть раньше общего, и общий бы его перебивал.
 */
function stylesAfterRoot(): Plugin {
  return {
    name: "echo-styles-after-root",
    apply: "build",
    enforce: "post",
    transformIndexHtml: {
      order: "post",
      handler(html) {
        const links = html.match(/[ \t]*<link rel="stylesheet"[^>]*>\n?/g) ?? [];
        const end = html.lastIndexOf("</body>");
        if (!links.length || end < 0) throw new Error("index.html: не нашли стили или </body>, проверьте stylesAfterRoot");
        const body = html.slice(0, end) + links.join("") + html.slice(end);
        return links.reduce((s, link) => s.replace(link, ""), body);
      },
    },
  };
}

// VITE_API_MODE=mock собирает кабинет с демо-API (для e2e и скриншотов).
// В обычной (боевой) сборке демо-код не попадает в бандл: см. src/api/index.ts и тест сборки.
export default defineConfig({
  plugins: [react(), stylesAfterRoot()],
  // Браузеры прежние (умолчание Vite 7): Vite 8 поднял бы порог до Safari 16.4 и Chrome 111.
  // Стили сжимает esbuild, как в Vite 7: Lightning CSS (умолчание Vite 8) ставит font после font-variant-numeric
  // в том же правиле, и цифры в кабинете теряют одинаковую ширину.
  build: {
    cssCodeSplit: false,
    cssMinify: "esbuild",
    target: ["chrome107", "edge107", "firefox104", "safari16"],
    rolldownOptions: {
      output: {
        codeSplitting: {
          groups: [
            // Стили своей группой: порядок правил тогда ровно как в styles/all.ts и не зависит от того, как сборщик нарезал код (сверка в scripts/check-bundle.mjs).
            { name: "styles", test: /\.css$/ },
            // React и маршруты меняются редко: отдельный файл остается в браузере после выката, заново качается только код кабинета.
            { name: "vendor", test: /node_modules[\\/](react|react-dom|react-router|react-router-dom|scheduler)[\\/]/ },
          ],
        },
      },
    },
  },
  server: { port: 5174, host: "127.0.0.1" },
  test: { environment: "jsdom", globals: false, setupFiles: ["./src/test-setup.ts"] }, // какие файлы и как запускать: vitest.config.mjs
});
