import type { FinBalance } from "../api/types";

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

/** Сумма известных значений и по скольким строкам она собрана. */
export interface FinanceViewTotal { amount_minor: number | null; known: number }

/** Прибыль по клиентам для просмотра (Issue #1671): без журнала расходов и операций банка. */
export interface FinanceViewProfit {
  month: string;
  through: string;
  today: string;
  rows: {
    id: string; name: string; site_url: string | null; accrued_minor: number | null; accrual_state: ProfitSite["accrual_state"];
    cost_minor: number | null; profit_minor: number | null; cost_incomplete: boolean;
  }[];
  accrued: FinanceViewTotal;
  /** incomplete: у скольких клиентов часть расходов ждет сверки и в сумму не вошла. */
  cost: FinanceViewTotal & { incomplete: number };
  /** accrued_minor: начислено тем же клиентам, по которым известна прибыль (для маржи). */
  profit: FinanceViewTotal & { accrued_minor: number | null };
  shared_minor: number | null;
  shared_incomplete: boolean;
}

/** Движение по одному выбранному счету. day null: расчеты с владельцем за месяц одной строкой. */
export interface FinanceViewAccount {
  month: string;
  today: string;
  account: { name: string; currency: string; read_at: string | null };
  /** Выписка есть за каждый прошедший день месяца. */
  complete: boolean;
  /** Операции в другой валюте: в строки и суммы не входят. */
  foreign_rows: number;
  /** Остаток по операциям не совпал с тем, что назвал банк (только текущий месяц). */
  mismatch: boolean;
  opening: FinBalance;
  closing: FinBalance;
  in_minor: number | null;
  out_minor: number | null;
  lines: { day: string | null; direction: "in" | "out"; amount_minor: number; title: string; category: string | null }[];
}
