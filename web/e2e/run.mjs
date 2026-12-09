// Сквозная проверка кабинета в браузере на демо-API: компьютер 1360×900 и iPhone 13.
// Падает при ошибках в консоли, горизонтальной прокрутке, букве «ё» и сломанных переходах.
// Запуск: npm run dev:mock &  затем  BASE=http://127.0.0.1:5174 node e2e/run.mjs [--shots]
import { createRequire } from "node:module";
import { mkdirSync } from "node:fs";

const { chromium, devices } = createRequire(import.meta.url)("playwright");
const BASE = process.env.BASE ?? "http://127.0.0.1:5174";
const SHOTS = process.argv.includes("--shots");
const OUT = new URL("./shots/", import.meta.url).pathname;
if (SHOTS) mkdirSync(OUT, { recursive: true });

const failures = [];
const check = (cond, msg) => {
  if (!cond) failures.push(msg);
};

async function noOverflow(page, label) {
  const [sw, iw] = await page.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth]);
  check(sw <= iw + 1, `${label}: горизонтальная прокрутка ${sw} > ${iw}`);
}
async function noYo(page, label) {
  const text = await page.locator("body").innerText();
  check(!/[ёЁ]/.test(text), `${label}: в тексте есть буква «ё»`);
}
async function shot(page, name) {
  if (SHOTS) await page.screenshot({ path: `${OUT}${name}.png`, fullPage: true });
}

export async function walk(label, contextOpts, scenarios) {
  const browser = await chromium.launch();
  try {
    for (const [name, fn] of Object.entries(scenarios)) {
      const ctx = await browser.newContext(contextOpts);
      const page = await ctx.newPage();
      const errors = [];
      page.on("pageerror", (e) => errors.push(e.message));
      page.on("console", (m) => {
        if (m.type() === "error" && !/fonts\.(googleapis|gstatic)|ERR_(TUNNEL|NAME|CONNECTION|PROXY)/.test(m.text())) errors.push(m.text());
      });
      const t = (s) => `${label}/${name}: ${s}`;
      const h = { page, check: (c, m) => check(c, t(m)), noOverflow: (l) => noOverflow(page, t(l)), noYo: (l) => noYo(page, t(l)), shot: (n) => shot(page, `${label}-${name}-${n}`), go: (path) => page.goto(`${BASE}${path}`),
        // Одна навигация сразу на нужный адрес с демо-входом и ожидание готового экрана. Две навигации подряд без ожидания
        // давали гонку: второй переход мог начаться раньше, чем демо-API сохранил состояние (ломалось под нагрузкой).
        start: async (scenario, path = "/") => {
          await page.goto(`${BASE}${path}${path.includes("?") ? "&" : "?"}mock=${scenario}&mock_login=1`);
          await page.locator(".app, .login").first().waitFor();
        },
      };
      try {
        await fn(h);
      } catch (e) {
        failures.push(t(`сценарий упал: ${process.env.FULL_ERRORS ? String(e.message) : String(e.message).split("\n")[0]}`));
        await shot(page, `${label}-${name}-FAIL`).catch(() => {});
      }
      check(errors.length === 0, t(`ошибки в консоли: ${errors.join(" | ")}`));
      await ctx.close();
    }
  } finally {
    await browser.close();
  }
}

import { scenarios as all } from "./scenarios.mjs";

// Отладка: ONLY=revoke,member (через запятую) и DEVICE=desktop|iphone13 запускают часть сценариев, REPEAT=N повторяет.
const only = process.env.ONLY?.split(",").filter(Boolean);
const scenarios = only ? Object.fromEntries(Object.entries(all).filter(([n]) => only.includes(n))) : all;
const device = process.env.DEVICE;
const repeat = Number(process.env.REPEAT ?? 1);

for (let i = 0; i < repeat; i++) {
  if (!device || device === "desktop") await walk("desktop", { viewport: { width: 1360, height: 900 } }, scenarios);
  if (!device || device === "iphone13") await walk("iphone13", { ...devices["iPhone 13"] }, scenarios);
}

if (failures.length) {
  console.error(`e2e: ${failures.length} ошибок`);
  for (const f of failures) console.error(" - " + f);
  process.exit(1);
}
console.log("e2e: все сценарии прошли (desktop + iPhone 13)");
