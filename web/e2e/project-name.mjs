// Запуск после npm run dev:mock. Тот же Playwright, что у e2e/run.mjs.
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import assert from "node:assert/strict";
import { parseClientConfig, renderClientBlog } from "../../site/lib/client-blog.mjs";

const { chromium } = createRequire(import.meta.url)("playwright");
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM });
try {
  const page = await browser.newPage();
  const word = "Ш".repeat(200);
  const cfg = parseClientConfig({ approved: {}, client_id: "c-aaaa1111", name: word.slice(0, 80), host: "blog.shop.example", site_url: "https://shop.example" });
  const cssBase = readFileSync(new URL("../../site/client-assets/blog.css", import.meta.url), "utf8");
  const cells = ["Материал", "Влагостойкость", "Производитель", "Комплектация", "Долговечность"];
  const article = {
    slug: "materials", title: "Материалы", description: "Сравнение", words: cells.length,
    date: "2026-12-25", updated: "2026-12-25", dateRu: "25 декабря 2026",
    content: `<div class="tablewrap"><table><tr>${cells.map(word => `<td>${word}</td>`).join("")}</tr></table></div>`,
  };
  const files = renderClientBlog(cfg, [article], { today: "2026-12-26", cssBase });
  async function check(label, table = false) {
    for (const width of [320, 360, 375, 390]) {
      await page.setViewportSize({ width, height: 800 });
      if (table) {
        const intact = await page.locator(".tablewrap").evaluate(wrap => {
          wrap.scrollLeft = 10;
          return wrap.scrollLeft > 0 && [...wrap.querySelectorAll("td")].every(cell => {
            const range = document.createRange();
            range.selectNodeContents(cell);
            return range.getClientRects().length === 1;
          });
        });
        assert.ok(intact, `Таблица на ${width} px должна прокручиваться без разрыва слов`);
      }
      const actual = await page.evaluate(() => document.documentElement.scrollWidth);
      assert.ok(actual <= width, `${label}: ${actual} > ${width}`);
    }
  }
  const show = path => page.setContent(files.get(path).replace('<link rel="stylesheet" href="/styles.css">', `<style>${files.get("styles.css")}</style>`));
  await show("index.html");
  await check("Блог");
  await show("materials/index.html");
  await check("Статья", true);
  await page.goto(`${process.env.BASE ?? "http://127.0.0.1:5174"}/settings?mock=connected&mock_login=1`);
  const row = page.locator('[data-setting="project"]');
  await row.locator(".set-value").evaluate((el, name) => { el.textContent = name; }, word);
  await check("Настройки");
  await row.locator("summary").click();
  await row.locator(".settings-dl dd.row > span").evaluate((el, name) => { el.textContent = name; }, word);
  await check("Открытая строка проекта");
} finally {
  await browser.close();
}
