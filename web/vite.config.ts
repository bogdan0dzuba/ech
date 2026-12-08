/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// VITE_API_MODE=mock собирает кабинет с демо-API (для e2e и скриншотов).
// В обычной (боевой) сборке демо-код не попадает в бандл: см. src/api/index.ts и тест сборки.
export default defineConfig({
  plugins: [react()],
  server: { port: 5174, host: "127.0.0.1" },
  test: { environment: "jsdom", globals: false, setupFiles: ["./src/test-setup.ts"], include: ["src/**/*.test.{ts,tsx}"] },
});
