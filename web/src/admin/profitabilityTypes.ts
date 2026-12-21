/** Суммы в копейках. null означает отсутствие данных или невозможность оценки. */
export type CostKind = "generation" | "revision" | "planning" | "acquisition" | "work" | "claude";

export type CostInput = { existing_cost_id: string; fin_transaction_id: string } | {
  client_id: string | null;
  fin_transaction_id: string | null;
  operation_key: string;
  confirm_similar?: boolean;
  kind: CostKind;
  occurred_on: string;
  amount_minor: number;
  model_name: string | null;
  tokens_in: number | null;
  tokens_out: number | null;
}

export interface CostEntry {
  id: string | null;
  client_id: string | null;
  occurred_on: string;
  amount_minor: number;
  state: "document" | "matched" | "void" | "conflict" | "probe";
  kind: CostKind | "probe";
  model_name: string | null;
  tokens_in: number | null;
  tokens_out: number | null;
}

interface ProfitAmounts {
  id: string;
  articles: number;
  accrued_minor: number | null;
  covered_minor: number | null;
  marked_minor: number | null;
  direct_minor: number | null;
  models_minor: number | null;
  unknown_probes: number;
  conflict: boolean;
  margin_minor: number | null;
  share_minor: number | null;
  result_minor: number | null;
}

export interface ProfitSite extends ProfitAmounts {
  name: string;
  site_url: string | null;
  accrual_state: "unissued" | "changed" | "paused" | "internal" | "no_package" | "free" | "price_missing" | "estimated";
  organization_id: string | null;
  organization_state: "linked" | "changed" | "missing" | "internal";
}

export interface ProfitOrganization extends ProfitAmounts {
  label: string;
  site_ids: string[];
}

export interface ProfitabilityReport {
  organizations: ProfitOrganization[];
  grouping_until: string;
  month: string;
  through: string;
  today: string;
  by_articles: boolean;
  sites: ProfitSite[];
  entries: CostEntry[];
  transactions: { id: string; client_id: string | null; occurred_on: string; amount_minor: number }[];
  subscription_minor: number | null;
  allocated_minor: number | null;
  direct_minor: number | null;
}
