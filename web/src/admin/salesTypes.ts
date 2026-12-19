import type { AuditLeadPage } from "../api/types";

export type SaleResult = "no_answer" | "callback" | "interested" | "report_sent" | "declined";
export type SaleReason = "budget" | "timing" | "no_need" | "other_supplier" | "not_given";
export interface SalesQuery {
  status?: string;
  before?: string;
  owner?: string;
  due?: string;
  result?: string;
}
export interface SaleSummary {
  revision: string;
  owner_id: string | null;
  next_on: string | null;
  result: SaleResult | null;
  reason: SaleReason | null;
}
export interface ActiveSales {
  enabled: true;
  page: AuditLeadPage;
  staff: string[];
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
export interface SaleDetail {
  lead_at: string;
  status: "in_work" | "done";
  events: SaleEvent[];
  can_link: boolean;
  projects?: { id: string; domain: string | null }[];
  project_id?: string | null;
}
type Plan = { owner_id: string; next_on: string | null };
export type SaleInput = { revision: string | null; expected_lead_at: string } & (
  | ({ kind: "plan" } & Plan)
  | ({ kind: "contact"; result: SaleResult; reason: SaleReason | null } & Plan)
  | { kind: "link"; project_id: string }
  | { kind: "unlink" }
);
