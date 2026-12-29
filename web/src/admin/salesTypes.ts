import type { AuditLeadPage } from "../api/types";

export type SaleResult = "no_answer" | "callback" | "interested" | "report_sent" | "declined";
export type SaleReason = "budget" | "timing" | "no_need" | "other_supplier" | "not_given";
export interface SalesQuery {
  status?: string;
  before?: string;
  owner?: string;
  due?: string;
  result?: string;
  kind?: "phone" | "telegram";
  /** Поиск по сайту, сотруднику, шагу и заметкам. */
  q?: string;
}
export interface SaleSummary {
  revision: string;
  owner_id: string | null;
  next_on: string | null;
  result: SaleResult | null;
  reason: SaleReason | null;
  /** Следующий шаг словами. */
  step: string | null;
  /** Откуда пришла заявка, внесенная вручную. */
  source: SaleSource | null;
}
export type SaleSource = "call" | "telegram" | "referral" | "event" | "other";
/** Путь с открытой формы сайта: сколько сайтов проверили, сколько увидели отчет, сколько оставили контакт. */
export interface SiteFunnel {
  days: number;
  /** Сколько раз нажали «Проверить сайт»; один сайт проверяют и несколько раз. */
  runs: number;
  checked: number;
  shown: number;
  leads: number;
  /** Последние, кто контакт не оставил. */
  without: { domain: string; at: string; shown: boolean; page?: string | null }[];
}
export interface ActiveSales {
  site?: SiteFunnel;
  enabled: true;
  page: AuditLeadPage;
  staff: string[];
  /** Имена сотрудников по идентификатору, включая тех, кто уже ушел, но остался в истории. */
  names: Record<string, string>;
  notes: Record<string, { count: number; last: string | null }>;
  me: string;
  today: string;
  summaries: Record<string, SaleSummary>;
}
export type SalesIndex = { enabled: false } | ActiveSales;
export interface SaleEvent extends SaleSummary {
  at: string;
  actor_id: string | null;
  kind: "start" | "finish" | "plan" | "contact" | "link" | "unlink";
}
export interface SaleNote {
  id: string;
  author_id: string | null;
  at: string;
  edited_at: string | null;
  /** null: заметка не расшифровалась. */
  text: string | null;
  mine: boolean;
}
export interface NewLead {
  site: string;
  contact_kind: "phone" | "telegram";
  contact: string;
  source: SaleSource;
  /** Человек обратился сам и ждет ответа: без этого контакт не записываем. */
  asked: true;
}
export interface SaleDetail {
  lead_at: string;
  status: "in_work" | "done";
  events: SaleEvent[];
  notes: SaleNote[];
  staff: string[];
  names: Record<string, string>;
  can_link: boolean;
  projects?: { id: string; domain: string | null }[];
  project_id?: string | null;
}
type Plan = { owner_id: string; next_on: string | null; step: string | null };
export type SaleInput = { revision: string | null; expected_lead_at: string } & (
  | ({ kind: "plan" } & Plan)
  | ({ kind: "contact"; result: SaleResult; reason: SaleReason | null } & Plan)
  | { kind: "link"; project_id: string }
  | { kind: "unlink" }
  | { kind: "reopen" }
);
