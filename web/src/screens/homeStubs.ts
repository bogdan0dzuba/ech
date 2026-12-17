// Заглушки API блоков Главной для тестов (B14.11): пустые, но честные ответы (нет сбора, тариф не назначен, плана нет).
// Тесты шагов запуска подмешивают их, чтобы блоки результатов не превращались в «Нет данных: не удалось загрузить».
import { vi } from "vitest";
import type { MetricDaySource, MetricPeriod } from "../api/types";

export function homeStubs() {
  return {
    getPackage: vi.fn().mockResolvedValue({ package: null, ends_on: null, months: [], totals: null, after_term: null, pipeline: null, reasons: [], previous: [], plans: [] }),
    getMetricPeriods: vi.fn((source: MetricDaySource, period: MetricPeriod) =>
      Promise.resolve({ source, title: "", origin: "", period, status: "no_data", reason: "not_collected_yet", metrics: [], current: null, previous: null, changes: null, compare_reason: null, no_control: null }),
    ),
    getMetricHistory: vi.fn((source: string) =>
      Promise.resolve({ source, title: "", origin: "", status: "no_data", reason: "not_collected_yet", kind: "window", weeks: 13, from: null, to: null, metrics: [], points: [] }),
    ),
    listPublishedResults: vi.fn().mockResolvedValue({ google: "not_connected", min_age_days: 14, items: [] }),
    getStrategy: vi.fn().mockResolvedValue({ site: null, strategy: null, versions: [], topic_set: null, vetoes: [], stale: [], builds_left: 30 }),
    getAiResults: vi.fn().mockResolvedValue({ panel_version: null, next_planned: null, systems: [], questions: [] }),
  };
}
