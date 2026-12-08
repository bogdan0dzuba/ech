import { createHttpApi } from "./client";
import type { Api } from "./types";

/**
 * Боевая сборка использует только createHttpApi. Демо-API грузится динамически и только при
 * VITE_API_MODE=mock: Vite вырезает эту ветку из боевого бандла (проверяет scripts/check-bundle.mjs, шаг CI).
 */
export async function createApi(): Promise<Api> {
  if (import.meta.env.VITE_API_MODE === "mock") {
    const { createMockApi } = await import("./mock");
    return createMockApi();
  }
  const origin = import.meta.env.VITE_API_ORIGIN;
  return createHttpApi(origin === undefined ? undefined : origin);
}

export const IS_MOCK = import.meta.env.VITE_API_MODE === "mock";
