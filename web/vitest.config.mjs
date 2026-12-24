import { globSync, readFileSync } from "node:fs";
import { mergeConfig } from "vitest/config";
import vite from "./vite.config.ts";

/**
 * Тесты кабинета (решение __PR__). У каждого файла, как и раньше, своя чистая страница, но отдельный процесс на файл не
 * заводится (vmThreads), и набор идет в полтора раза быстрее. В таком режиме window.location, как в настоящем браузере,
 * подменить нельзя. Файлы, где подмена есть, находим по тексту и ведем отдельными процессами (forks). Пропущенный
 * отбором файл не проскочит молча: он упадет с «Cannot redefine property: location».
 */
const TESTS = "src/**/*.test.{ts,tsx}";
const REPLACES_LOCATION = /(defineProperty\(\s*(window|globalThis)\s*,|stubGlobal\()\s*["'`]location["'`]/;
const forked = globSync(TESTS, { cwd: import.meta.dirname }).filter((file) =>
  REPLACES_LOCATION.test(readFileSync(`${import.meta.dirname}/${file}`, "utf8")));

export default mergeConfig(vite, {
  test: {
    projects: [
      { extends: true, test: { name: "страницы", pool: "vmThreads", include: [TESTS], exclude: forked } },
      { extends: true, test: { name: "страницы с подменой адреса", pool: "forks", include: forked } },
    ],
  },
});
