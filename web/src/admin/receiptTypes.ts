/** Приход без клиента. Подсказка есть, только когда клиент один: site по адресу в назначении, payer по прежним платежам. */
export interface ReceiptItem {
  id: string;
  day: string;
  amount_minor: number;
  currency: string;
  payer: string;
  purpose: string;
  suggestion: { client_id: string; by: "site" | "payer" } | null;
}

export interface ReceiptClient {
  id: string;
  name: string;
  site_url: string | null;
  /** Первый неоплаченный день. */
  next_from: string;
  awaits_first_article: boolean;
  /** Цена месяца. Поля нет: сотруднику цены не открыты. */
  price_minor?: number | null;
}

export interface ReceiptAssigned {
  id: string;
  client_name: string;
  period_from: string;
  period_to: string;
}

export interface ReceiptQueue {
  account: string;
  today: string;
  total: number;
  /** Когда выписка счета последний раз прочитана. null: еще ни разу. */
  read_at: string | null;
  read_failed: boolean;
  items: ReceiptItem[];
  clients: ReceiptClient[];
  /** Последние привязки: только суперадмину, он может отменить. */
  recent?: (ReceiptAssigned & Pick<ReceiptItem, "day" | "amount_minor" | "currency">)[];
}

export interface ReceiptAssign {
  client_id: string;
  period_from: string;
  period_to: string;
  /** Такую же сумму вносили вручную, но это другие деньги. */
  confirm_other_payment?: boolean;
  confirm_other_project?: boolean;
}

export interface ReceiptOverlap {
  period_from: string;
  period_to: string;
  /** Та же сумма внесена руками и не связана с выпиской: это может быть та же оплата. */
  same_money: boolean;
}
