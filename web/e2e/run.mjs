// Сквозная проверка кабинета в браузере на демо-API: компьютер 1360×900 и iPhone 13.
// Падает при ошибках в консоли, горизонтальной прокрутке, букве «ё» и сломанных переходах.
// В CI идет на готовой сборке с действующей политикой содержимого страниц (e2e/serve.mjs): запрещенная ею загрузка видна как
// ошибка в консоли. Запуск: npm run build:mock && node e2e/serve.mjs &  (или npm run dev:mock &, тогда без политики), затем
// BASE=http://127.0.0.1:5174 node e2e/run.mjs [--shots]
import { createRequire } from "node:module";
import { mkdirSync } from "node:fs";
import { duration, partition } from "./shards.mjs";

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
  // Кнопка или поле шире рамки шага прокрутки страницы не дает, но перечеркивает рамку (приемка PR 687, iPhone 13).
  const out = await page.evaluate(() => {
    const bad = [];
    for (const box of document.querySelectorAll(".step, .ai-task, .dns-rec")) {
      const r = box.getBoundingClientRect();
      if (r.width === 0) continue;
      for (const el of box.querySelectorAll("button, a.btn, input")) {
        const e = el.getBoundingClientRect();
        if (e.width > 0 && (e.right > r.right + 1 || e.left < r.left - 1)) bad.push(`${(el.textContent || el.getAttribute("aria-label") || el.tagName).trim().slice(0, 40)} (${Math.round(e.right - r.right)} px)`);
      }
    }
    return bad;
  });
  check(out.length === 0, `${label}: выходит за рамку шага: ${out.join("; ")}`);
}
async function noYo(page, label) {
  const text = await page.locator("body").innerText();
  check(!/[ёЁ]/.test(text), `${label}: в тексте есть буква «ё»`);
}
// Снимок всей страницы в Chrome на миг сжимает окно до 1x1: срабатывают границы ширины, и открытое меню может закрыться.
// Поэтому открытое меню снимаем с fullPage = false.
async function shot(page, name, fullPage = true) {
  if (SHOTS) await page.screenshot({ path: `${OUT}${name}.png`, fullPage });
}

export async function walk(label, contextOpts, scenarios) {
  // E2E_CHANNEL=chrome: браузер Chrome, уже стоящий в образе runner (в CI), без загрузки Chromium и apt-зависимостей. Без переменной: Chromium Playwright.
  const browser = await chromium.launch(process.env.E2E_CHANNEL ? { channel: process.env.E2E_CHANNEL } : {});
  try {
    const queue = Object.entries(scenarios).sort(([a], [b]) => duration(b, label) - duration(a, label));
    // Буфер обмена может быть общим для контекстов Chrome. Сценарии, которые
    // читают или пишут его, выполняем последовательно друг с другом.
    const clipboard = new Set(["blogSection", "blogDnsGuide", "manualPublish", "help"]);
    // Сценарии без соседа: при втором параллельном контексте на занятом runner они падали по таймауту ожидания
    // (adminClients: 11 падений в 7 коммитах 19.12 22:49 - 20.12 13:38 после PR 1057, при перезапуске проходил; Issue #931). Идут первыми, по одному.
    const alone = new Set(["adminClients"]);
    for (const entry of queue.filter(([name]) => alone.has(name))) await runScenario(entry);
    queue.splice(0, queue.length, ...queue.filter(([name]) => !alone.has(name)));
    let clipboardTurn = Promise.resolve();
    async function runScenario([name, fn]) {
      const started = performance.now();
      const ctx = await browser.newContext(contextOpts);
      const page = await ctx.newPage();
      const errors = [];
      page.on("pageerror", (e) => errors.push(e.message));
      // ext.example: чужой скрипт, который подставляет сам сценарий bootStale
      ctx.on("console", (m) => { // и всплывающие окна (печать предложения)
        if (m.type() === "error" && !/fonts\.(googleapis|gstatic)|ERR_(TUNNEL|NAME|CONNECTION|PROXY)|https:\/\/ext\.example\//.test(m.text())) errors.push(m.text());
      });
      const t = (s) => `${label}/${name}: ${s}`;
      const h = { page, check: (c, m) => check(c, t(m)), noOverflow: (l) => noOverflow(page, t(l)), noYo: (l) => noYo(page, t(l)), shot: (n, full) => shot(page, `${label}-${name}-${n}`, full), go: (path) => page.goto(`${BASE}${path}`),
        // Одна навигация сразу на нужный адрес с демо-входом и ожидание готового экрана. Две навигации подряд без ожидания
        // давали гонку: второй переход мог начаться раньше, чем демо-API сохранил состояние (ломалось под нагрузкой).
        start: async (scenario, path = "/") => {
          await page.goto(`${BASE}${path}${path.includes("?") ? "&" : "?"}mock=${scenario}&mock_login=1`);
          // Демо-вход выполняется при создании API, поэтому ждем кабинет, а не экран входа.
          await page.locator(".v10-shell").waitFor();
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
      console.log("E2E_TIMING " + JSON.stringify({ device: label, scenario: name, ms: Math.round(performance.now() - started) }));
    }
    async function worker() {
      while (queue.length) {
        const entry = queue.shift();
        if (clipboard.has(entry[0])) {
          const turn = clipboardTurn.then(() => runScenario(entry));
          clipboardTurn = turn;
          await turn;
        } else {
          await runScenario(entry);
        }
      }
    }
    await Promise.all([worker(), worker()]);
  } finally {
    await browser.close();
  }
}

import { scenarios as all } from "./scenarios.mjs";
import { lookScenarios } from "./look.mjs";
import { siteScenarios } from "./sites.mjs";
const allScenarios = { ...all, ...siteScenarios, ...lookScenarios };

// Отладка: ONLY=revoke,member (через запятую) и DEVICE=desktop|iphone13 запускают часть сценариев, REPEAT=N повторяет.
const only = process.env.ONLY?.split(",").filter(Boolean);
const unknown = (only ?? []).filter((n) => !(n in allScenarios));
if (unknown.length) {
  console.error(`e2e: нет сценариев: ${unknown.join(", ")}. Есть: ${Object.keys(allScenarios).join(", ")}`);
  process.exit(2);
}
const picked = only ? Object.entries(allScenarios).filter(([n]) => only.includes(n)) : Object.entries(allScenarios);
// Часть сценариев для одной машины CI: E2E_SHARD=k/n (.github/workflows/ci.yml).
// Каждый сценарий ровно в одной части; часть без сценариев или неверное значение это ошибка, а не «все прошли».
const shard = process.env.E2E_SHARD;
let scenarios = Object.fromEntries(picked);
if (shard !== undefined) {
  const m = /^(\d+)\/(\d+)$/.exec(shard);
  const k = m ? Number(m[1]) : 0;
  const n = m ? Number(m[2]) : 0;
  if (!m || k < 1 || k > n) {
    console.error(`e2e: E2E_SHARD должна быть вида k/n (1 <= k <= n), а не «${shard}»`);
    process.exit(2);
  }
  if (!Number.isSafeInteger(n) || n > picked.length) {
    console.error(`e2e: части ${shard} не соответствуют числу сценариев`);
    process.exit(2);
  }
  scenarios = Object.fromEntries(partition(picked, n, process.env.DEVICE)[k - 1]);
  if (!Object.keys(scenarios).length) {
    console.error(`e2e: части ${shard} не досталось ни одного сценария`);
    process.exit(2);
  }
  console.log(`e2e: часть ${shard}, сценарии (${Object.keys(scenarios).length} из ${picked.length}): ${Object.keys(scenarios).join(", ")}`);
}
const device = process.env.DEVICE;
if (device && !["desktop", "iphone13"].includes(device)) {
  console.error(`e2e: DEVICE должен быть desktop или iphone13, а не «${device}»`);
  process.exit(2);
}
const repeat = process.env.REPEAT === undefined ? 1 : Number(process.env.REPEAT);
if (!Number.isInteger(repeat) || repeat < 1) {
  console.error(`e2e: REPEAT должен быть целым числом от 1, а не «${process.env.REPEAT}»`);
  process.exit(2);
}

for (let i = 0; i < repeat; i++) {
  if (!device || device === "desktop") await walk("desktop", { viewport: { width: 1360, height: 900 } }, scenarios);
  if (!device || device === "iphone13") await walk("iphone13", { ...devices["iPhone 13"] }, scenarios);
}

if (failures.length) {
  console.error(`e2e: ${failures.length} ошибок`);
  for (const f of failures) console.error(" - " + f);
  process.exit(1);
}
// По одному дополнительному визуальному прогону на устройство. Снимки входят в тот же артефакт.
if (SHOTS && !only && (!shard || shard.startsWith("2/") || shard === "1/1")) await import("./visual-v10.mjs");
console.log(`e2e: все сценарии прошли (${device ?? "desktop + iPhone 13"}${shard ? `, часть ${shard}` : ""})`);
