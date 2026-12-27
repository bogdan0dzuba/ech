import type { ClientInviteMailStatus, PackageKind, SeenTerms, ServicePlan } from "../api/types";
import type { ReceiptItem } from "./receiptTypes";

export interface StaffName {
  id: string;
  name: string;
}

/** Заявка, из которой открыли форму. Контакта здесь нет. */
export interface SaleForClient {
  id: string;
  host: string;
  lead_at: string;
  revision: string | null;
  owner_id: string | null;
}

/** Из чего выбирать в форме нового клиента. Поля нет: раздел сотруднику закрыт. */
export interface ClientForm {
  me: string;
  /** Регистрация закрыта: новый адрес пригласит только суперадмин. */
  signup_closed: boolean;
  staff: StaffName[];
  plans?: ServicePlan[];
  receipts?: Omit<ReceiptItem, "suggestion">[];
  sale?: SaleForClient | { error: "section_closed" | "not_found" | "already_client" | "already_linked" };
}

export interface NewClient {
  site: string;
  company?: string;
  lead_id: string;
  referred_by?: string;
  contact_name?: string;
  contact_email?: string;
  contact_phone?: string;
  invite: boolean;
  plan?: { plan_id: string; kind: PackageKind; seen: SeenTerms; price_minor?: number; trial_days?: number };
  receipt?: { id: string; months: number; confirm_other_project?: boolean };
  sale?: { id: string; expected_lead_at: string; revision: string | null };
}

export interface ClientAdded {
  id: string;
  name: string;
  /** invited: ушло приглашение; opened: у адреса уже есть аккаунт, вход открыт сразу; null: клиента не приглашали. */
  login: "invited" | "opened" | null;
  mail_status: ClientInviteMailStatus | null;
}
