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
  /** Отпечаток условий тарифа: сменился, значит, предложенный период устарел. Уходит обратно с привязкой. */
  terms: string;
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
  recent?: ReceiptLinked[];
  /** Привязок больше, чем в recent. */
  recent_more?: boolean;
}

/** payment_id: какую привязку видит человек. Приход могли уже отдать другому клиенту, ту привязку отмена не тронет. */
export type ReceiptLinked = ReceiptAssigned & Pick<ReceiptItem, "day" | "amount_minor" | "currency"> & { payment_id: string };

/** Для «Ждет решения» в «Клиентах»: сколько приходов ждут и прочиталась ли выписка. */
export interface ReceiptsWaiting {
  total: number;
  read_failed: boolean;
}

export interface ReceiptAssign {
  client_id: string;
  period_from: string;
  period_to: string;
  /** Условия, под которые выбирали период. Уже другие: 409 terms_changed. */
  terms: string;
  /** Такую же сумму вносили вручную, но это другие деньги. */
  confirm_other_payment?: boolean;
  confirm_other_project?: boolean;
  /** «Это та же оплата»: связать именно с этой записью. Ее уже нет: 409 payment_changed, новая не появится. */
  payment_id?: string;
}

export interface ReceiptOverlap {
  period_from: string;
  period_to: string;
  /** Та же сумма внесена руками и не связана с выпиской: это может быть та же оплата. */
  same_money: boolean;
  /** Есть только у той же суммы. */
  payment_id?: string;
}
