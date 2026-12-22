import { describe, expect, it } from "vitest";

/**
 * На дисках Mac и Windows имена, разные только регистром букв, это один файл: import "./Notify" брал notify.ts вместо
 * Notify.tsx, и кабинет там не собирался. Логику экрана называем с Model: Notify.tsx и notifyModel.ts.
 */
export function clashes(paths: string[]): string[][] {
  const byName = new Map<string, string[]>();
  for (const path of paths) {
    const name = path.replace(/\.(tsx?|jsx?|mjs|json)$/, "").toLowerCase();
    byName.set(name, [...(byName.get(name) ?? []), path]);
  }
  return [...byName.values()].filter((same) => same.length > 1);
}

describe("имена файлов кабинета", () => {
  it("не отличаются только регистром или расширением", () => {
    const paths = Object.keys(import.meta.glob("./**/*.{ts,tsx,js,jsx,mjs,json}"));
    expect(paths.length).toBeGreaterThan(300);
    expect(clashes(paths)).toEqual([]);
  });

  it("проверка видит пару компонента и логики", () => {
    expect(clashes(["./home/PackageNow.tsx", "./home/packageNow.ts", "./home/block.tsx"])).toEqual([["./home/PackageNow.tsx", "./home/packageNow.ts"]]);
  });
});
