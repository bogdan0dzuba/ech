import { describe, expect, it } from "vitest";

/** Сборка обещает Safari 16 (vite.config.ts), а выражения «просмотр назад» он знает только с 16.4: экран падал бы при первом вызове. */
const LOOKBEHIND = /\(\?<[=!]/;

const sources = import.meta.glob<string>(["./**/*.ts", "./**/*.tsx", "!./**/*.test.ts", "!./**/*.test.tsx"], { query: "?raw", import: "default", eager: true });

describe("регулярные выражения и старый Safari", () => {
  it("в коде кабинета нет просмотра назад", () => {
    expect(Object.keys(sources).length).toBeGreaterThan(100);
    expect(Object.entries(sources).filter(([, text]) => LOOKBEHIND.test(text)).map(([name]) => name)).toEqual([]);
  });

  it("в публичной демонстрации просмотра назад нет", async () => {
    const [demo] = Object.values(import.meta.glob<string>("../../site/static/demo/index.html", { query: "?raw", import: "default", eager: true }));
    expect(demo).toContain("Демо кабинета Echo AI");
    expect(LOOKBEHIND.test(demo)).toBe(false);
  });
});
