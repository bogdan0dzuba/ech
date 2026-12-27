// Одна форма нового клиента (Issue #1671): что уходит на сервер и что сказать об ошибке. Без React и сети.
import { ApiRequestError, type PackageKind } from "../api/types";
import { aiKeyErrorText } from "./aiKeysModel";
import type { ClientAdded, ClientForm, NewClient, SaleForClient } from "./clientAddTypes";
import { ERROR_TEXT, mailText, seenTerms } from "./clientInvitesModel";
import { parseRubles } from "./paymentsModel";

export const MAX_MONTHS = 36;
const MAX_TRIAL = 366;

export interface ClientDraft {
  site: string;
  company: string;
  lead: string;
  referrer: string;
  name: string;
  email: string;
  phone: string;
  invite: boolean;
  plan: string;
  kind: PackageKind;
  /** Своя цена месяца в рублях; пусто: из тарифа. */
  price: string;
  trialDays: string;
  receipt: string;
  months: string;
  otherPayment: boolean;
}

/** После перечитывания: раздел закрыли, его поля с экрана ушли, значит, и отправлять их нельзя. */
export const keepOpen = (d: ClientDraft, form: ClientForm): ClientDraft => ({ ...d, plan: form.plans ? d.plan : "", receipt: form.receipts ? d.receipt : "" });

export const saleOf = (form: ClientForm): SaleForClient | null => (form.sale && !("error" in form.sale) ? form.sale : null);

/** Форма при открытии: ведет заявку тот же человек, что вел переговоры, иначе я сам. */
export function firstDraft(form: ClientForm, receipt = ""): ClientDraft {
  const sale = saleOf(form);
  const known = (id: string | null | undefined) => (form.staff.some((s) => s.id === id) ? id! : null);
  return { site: sale?.host ?? "", company: "", lead: known(sale?.owner_id) ?? known(form.me) ?? "", referrer: "", name: "", email: "", phone: "", invite: false,
    plan: receipt && form.plans?.length === 1 ? form.plans[0].id : "", kind: "paid", price: "", trialDays: "14", receipt: form.receipts ? receipt : "", months: "1", otherPayment: false };
}

const whole = (text: string, max: number) => (/^\d{1,3}$/.test(text.trim()) && Number(text) >= 1 && Number(text) <= max ? Number(text) : null);
export const monthsOf = (d: ClientDraft) => whole(d.months, MAX_MONTHS);

/** Что ждали за оплаченные месяцы, в копейках. null: цены нет или число месяцев не введено. */
export function expectedMinor(d: ClientDraft, form: ClientForm): number | null {
  const months = monthsOf(d), plan = form.plans?.find((p) => p.id === d.plan);
  const price = d.price.trim() ? parseRubles(d.price) : plan?.price_minor;
  return d.kind === "paid" && plan && months && price ? price * months : null;
}

/** Тело запроса. Строка: чего не хватает. */
export function clientBody(d: ClientDraft, form: ClientForm): NewClient | string {
  if (!d.site.trim()) return "Введите адрес сайта.";
  const staff = (id: string) => form.staff.some((s) => s.id === id);
  if (!staff(d.lead)) return "Выберите, кто ведет клиента.";
  if (d.referrer && !staff(d.referrer)) return "Сотрудника, который привел клиента, больше нет в списке. Выберите другого или «Не указан».";
  if (d.invite && !d.email.trim()) return "Чтобы отправить приглашение, введите почту клиента.";
  const body: NewClient = { site: d.site.trim(), lead_id: d.lead, invite: d.invite };
  if (d.company.trim()) body.company = d.company.trim();
  if (d.referrer) body.referred_by = d.referrer;
  if (d.name.trim()) body.contact_name = d.name.trim();
  if (d.email.trim()) body.contact_email = d.email.trim();
  if (d.phone.trim()) body.contact_phone = d.phone.trim();
  if (d.plan) {
    const plan = form.plans?.find((p) => p.id === d.plan);
    if (!plan) return "Выбранный тариф убрали в архив. Выберите другой.";
    body.plan = { plan_id: d.plan, kind: d.kind, seen: seenTerms(plan) };
    if (d.kind === "paid" && d.price.trim()) {
      const price = parseRubles(d.price);
      if (price === null) return "Цена в месяц: рубли, например 12 300.";
      body.plan.price_minor = price;
    }
    if (d.kind === "trial") {
      const days = whole(d.trialDays, MAX_TRIAL);
      if (days === null) return `Пробный период: от 1 до ${MAX_TRIAL} дней.`;
      body.plan.trial_days = days;
    }
  }
  if (d.receipt) {
    if (!form.receipts?.some((r) => r.id === d.receipt)) return "Выбранный платеж уже привязали или разметили. Выберите другой или «Без оплаты».";
    if (body.plan?.kind !== "paid") return "К оплате нужен платный тариф: выберите его.";
    const months = monthsOf(d);
    if (months === null) return `Оплачено месяцев: от 1 до ${MAX_MONTHS}.`;
    body.receipt = { id: d.receipt, months, ...(d.otherPayment ? { confirm_other_project: true } : {}) };
  }
  const sale = saleOf(form);
  if (sale) body.sale = { id: sale.id, expected_lead_at: sale.lead_at, revision: sale.revision };
  return body;
}

export const SALE_ERROR: Record<string, string> = {
  section_closed: "Заявки вам не открыты: клиент добавится без связи с заявкой.",
  not_found: "Этой заявки уже нет: клиент добавится без связи с ней.",
  already_client: "Человек из этой заявки уже завел кабинет сам. Проверьте список клиентов, прежде чем добавлять еще одного.",
  already_linked: "Эта заявка уже связана с клиентом. Проверьте список клиентов, прежде чем добавлять еще одного.",
};

const ADD_ERROR: Record<string, string> = {
  bad_url: "Проверьте адрес сайта, например company.ru.",
  social_url: "Это страница в соцсети, а нужен адрес сайта, например company.ru.",
  bad_name: "Название компании и имя: до 200 знаков, без адресов и ссылок.",
  bad_email: "Почта записана с ошибкой.",
  bad_phone: "Телефон: цифры, пробелы, плюс в начале, скобки и дефис; не меньше 5 цифр.",
  project_limit: "У выбранного сотрудника больше нет места для сайтов. Выберите другого.",
  project_exists: "Выбранному сотруднику этот сайт добавить нельзя. Выберите другого ведущего или спросите владельца.",
  staff_unavailable: "Выбранный сотрудник больше не ведет клиентов. Выберите другого.",
  referrer_unavailable: "Сотрудника, который привел клиента, больше нет в списке. Выберите другого.",
  section_closed: "Часть формы вам больше не открыта, поэтому она убрана. Проверьте остальное и отправьте еще раз.",
  plan_not_found: "Такого тарифа больше нет. Выберите другой.",
  plan_inactive: "Тариф убрали в архив. Выберите другой.",
  receipt_not_open: "Этот платеж уже привязали или разметили. Выберите другой или «Без оплаты».",
  account_not_chosen: "Владелец сменил выбор счета. Обновите страницу.",
  lead_changed: "Заявку только что изменили. Свежие данные загружены, отправьте форму еще раз.",
  stale_sale: "Заявку только что изменили. Свежие данные загружены, отправьте форму еще раз.",
  already_linked: "Заявку только что связали с другим клиентом. Проверьте список.",
  not_found: "Этой заявки уже нет. Отправьте еще раз: клиент добавится без связи с ней.",
  project_unavailable: "Человек из этой заявки уже завел кабинет сам. Проверьте список клиентов.",
  signup_closed: "Регистрация закрыта: новый адрес пригласит только суперадмин. Снимите галочку, почта останется для связи.",
  paid_project_required: "Без оплаты новый сайт сейчас не завести: выберите поступление.",
  try_again: "Данные изменились, пока форма отправлялась. Отправьте еще раз.",
};

/** Любой отказ сервера: ничего не записано, введенное остается в форме. */
export function addErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) return ADD_ERROR[e.code] ?? ERROR_TEXT[e.code] ?? aiKeyErrorText(e);
  return aiKeyErrorText(e);
}

export function addedText(r: ClientAdded): string {
  if (r.login === "opened") return "Клиент добавлен. У него уже был аккаунт, вход в кабинет открыт.";
  if (r.login === "invited") return r.mail_status === "accepted" ? "Клиент добавлен, приглашение отправлено." : `Клиент добавлен. ${mailText(r.mail_status)}`;
  return "Клиент добавлен.";
}
