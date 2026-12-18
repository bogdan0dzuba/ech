import { afterEach } from "vitest";
import { cleanup } from "@testing-library/react";
import { clearDiscoverCache } from "./discoverCache";
import { clearBriefDrafts } from "./briefDrafts";

afterEach(() => {
  cleanup();
  clearDiscoverCache(); // прежний поиск ресурсов не должен переходить из теста в тест
  clearBriefDrafts(); // несохраненные правки анкеты тоже
});
