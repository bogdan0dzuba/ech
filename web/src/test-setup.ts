import { afterEach } from "vitest";
import { cleanup } from "@testing-library/react";
import { clearDiscoverCache } from "./discoverCache";

afterEach(() => {
  cleanup();
  clearDiscoverCache(); // прежний поиск ресурсов не должен переходить из теста в тест
});
