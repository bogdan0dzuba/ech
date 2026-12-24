import { useCallback, useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { AuditEntry, AuditValue } from "../api/types";
import { Banner, EmptyState, ErrorState, LoadingBlock, PageHead } from "../ui/kit";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import { aiKeyErrorText, fmtDateTime, isAdminOnly, isSectionClosed } from "./aiKeysModel";

/** Понятные названия действий. Незнакомое действие показываем как есть: журнал не прячет записи. */
export const ACTION_LABEL: Record<string, string> = {
  "client.prepare": "Создана карточка для оплаты",
  "client.invite_link": "Приглашение связано с оплаченной карточкой",
  "client.test": "Изменена метка «Тест» у проекта",
  "client.claimed": "Клиент получил доступ к оплаченной карточке",
  "admin.grant": "Выданы права админа",
  "admin.revoke": "Сняты права админа",
  "admin.sections": "Изменены доступы админа",
  "admin.invite": "Приглашение админа",
  "admin.invite_cancel": "Приглашение отменено",
  "admin.invite_used": "Приглашение использовано",
  "team_project.assign": "Изменен общий сайт команды",
  "admin.totp_enroll": "Подключено приложение для кодов",
  "admin.totp_reset": "Сброшено приложение для кодов админа",
  "admin.totp_recovery_regenerate": "Выпущены новые коды восстановления",
  "admin.mfa_recovery_used": "Вход по коду восстановления",
  "admin.mfa_locked": "Ввод кода заблокирован после неверных попыток",
  "admin.mfa_blocked": "Ввод кода закрыт до сброса после 20 неверных попыток",
  "role.grant_super_admin": "Выдана роль суперадмина",
  "signup.mode": "Изменен режим регистрации",
  "signup.allow_add": "Добавлен в список допуска",
  "signup.allow_remove": "Убран из списка допуска",
  "ai_key.create": "Добавлен ключ ИИ",
  "ai_key.update": "Изменен ключ ИИ",
  "ai_key.delete": "Удален ключ ИИ",
  "ai_key.primary": "Сменен основной ключ ИИ",
  "ai_key.check": "Проверка ключа ИИ",
  "notify_bot.set": "Сохранен токен Telegram-бота",
  "notify_bot.webhook": "Webhook Telegram-бота",
  "notify_bot.remove": "Удален Telegram-бот",
  "site_audit.create": "Запущен аудит сайта для продажи",
  "site_audit.pdf": "Скачан PDF аудита для продажи",
  "staff_chat.code": "Выдан код для диагностики через бота",
  "staff_chat.linked": "Подключена диагностика через бота",
  "staff_chat.unlinked": "Диагностика через бота отключена",
  "audit_lead.reveal": "Показан контакт заявки аудита",
  "audit_lead.status": "Изменен статус заявки аудита",
  "audit_lead.erase": "Удалена заявка аудита",
  "audit_lead.erase_by_contact": "Удалены заявки аудита по контакту (отзыв согласия)",
  "audit_lead.expire": "Заявки аудита удалены по сроку хранения",
  "audit_consent.set": "Включен сбор контактов аудита",
  "audit_consent.off": "Выключен сбор контактов аудита",
  "ai_probe.work_unavailable": "Замер прерван из-за остановки работ",
  "domain_move.prepare": "Подготовлена карточка для нового домена",
  "domain_move.activate": "Выдан доступ к новому домену",
  "domain_move.cancel": "Подготовка нового домена отменена",
  "project.handoff": "Проект передан другому сотруднику",
  "client.stall_seen": "Замечен застой в ходе работы клиента",
  "client.stall_cleared": "Застой клиента снят",
  "client.stall_alert": "Команде отправлено оповещение о застое",
  "client.stall_alert_failed": "Оповещение о застое не отправлено",
  "client.stall_scan": "Последняя проверка застоев",
  "client.stall_note": "Сменилась причина застоя",
  "client.queue_digest": "Команде отправлена сводка очереди",
  "client.queue_digest_failed": "Сводка очереди не отправлена",
  "team_alert.code": "Выдан код для чата оповещений",
  "team_alert.linked": "Подключен чат оповещений",
  "team_alert.unlink": "Чат оповещений отключен",
  "team_alert.blocked": "Бот удален из чата оповещений",
  "bank_feed.token": "Сохранен токен банка",
  "bank_feed.accounts": "Изменен выбор счетов банка",
  "finance.account_hide": "Счет банка убран из «Финансов»",
  "finance.account_show": "Счет банка возвращен в «Финансы»",
  "bank_feed.show_payer": "Изменен показ плательщика в приходах",
  "bank_feed.code": "Выдан код для чата приходов",
  "bank_feed.linked": "Подключен чат приходов",
  "bank_feed.unlinked": "Чат приходов отключен",
  "bank_feed.remove": "Приходы на счет отключены, токен банка стерт",
};

const GROUPS = [
  { id: "", label: "Все действия" },
  { id: "admin", label: "Админы и доступы" },
  { id: "signup", label: "Регистрация" },
  { id: "ai_key", label: "Ключи ИИ" },
  { id: "notify_bot", label: "Telegram-бот" },
  { id: "team_alert", label: "Чат оповещений команды" },
  { id: "bank_feed", label: "Приходы на счет" },
  { id: "site_audit", label: "Аудит для продаж" },
  { id: "audit_lead", label: "Заявки аудита" },
  { id: "audit_consent", label: "Согласие на сбор контактов" },
  { id: "ai_probe", label: "Замеры нейросетей" },
  { id: "team_project", label: "Общий сайт команды" },
  { id: "domain_move", label: "Переходы на другой домен" },
  { id: "project", label: "Передача проектов сотрудникам" },
  { id: "role", label: "Роли" },
];

const ROLE_LABEL: Record<string, string> = { super_admin: "суперадмин", admin: "админ", system: "система" };

const showValue = (v: AuditValue): string => (v === null ? "нет данных" : v === true ? "да" : v === false ? "нет" : String(v));

export function detailText(d: AuditEntry["detail"], action = ""): string {
  if (action === "ai_probe.work_unavailable") return "Нет допуска к работе. Система — " + (d.system ?? "нет данных");
  const reasons: Record<string, string> = {
    relocation: "Сайт переехал", correction: "Исправление домена", new_site: "Новый сайт",
    client_request: "По просьбе клиента", duplicate: "Дубликат", error: "Ошибка подготовки", other: "Другая причина",
  };
  const labels: Record<string, string> = { cancel_reason: "Причина отмены" };
  if (action.startsWith("domain_move.")) labels.reason = "Причина перехода";
  const safe = (v: AuditValue) => typeof v === "string" && /^[a-f0-9]{32,}$/i.test(v) ? "" : showValue(v);
  const parts = Object.entries(d)
    .filter(([k]) => !/(^|_)(hash|digest|stamp|sha1|sha256|sha512)(_|$)/i.test(k))
    .map(([k, v]) => {
      const value = typeof v === "string" && Object.prototype.hasOwnProperty.call(labels, k) ? reasons[v] ?? safe(v)
        : Array.isArray(v) ? v.map(safe).filter(Boolean).join(", ") || "пусто" : safe(v);
      return value ? `${labels[k] ?? k}: ${value}` : "";
    }).filter(Boolean);
  return parts.length ? parts.join("; ") : "нет данных";
}

export default function Audit() {
  const api = useApi();
  const [group, setGroup] = useState("");
  const [items, setItems] = useState<AuditEntry[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [error, setError] = useState<unknown>(null);
  const [more, setMore] = useState(false);

  const load = useCallback(
    async (before?: string) => {
      if (before) setMore(true);
      else setState("loading");
      try {
        const page = await api.listAudit({ action: group || undefined, before });
        setItems((old) => (before ? [...old, ...page.items] : page.items));
        setNext(page.next_before);
        setState("ready");
        setError(null);
      } catch (e) {
        setError(e);
        if (!before) setState("error");
        else setState("ready");
      } finally {
        setMore(false);
      }
    },
    [api, group],
  );
  useEffect(() => {
    void load();
  }, [load]);

  if (state === "error") {
    if (isAdminOnly(error)) return <AdminOnlyNotice />;
    if (isSectionClosed(error)) return <SectionClosedNotice />;
  }
  return (
    <div className="stack-lg">
      <PageHead title="Журнал действий" sub="Кто и что менял в админке: ключи, роли, допуск регистрации. Значений ключей, логинов и адресов здесь нет." />
      <div className="field" style={{ maxWidth: 280 }}>
        <label htmlFor="audit-group">Показать</label>
        <select id="audit-group" className="input" value={group} onChange={(e) => setGroup(e.target.value)}>
          {GROUPS.map((g) => (
            <option key={g.id} value={g.id}>
              {g.label}
            </option>
          ))}
        </select>
      </div>
      {state === "loading" && <LoadingBlock rows={4} label="Загружаем журнал" />}
      {state === "error" && <ErrorState title="Не удалось загрузить журнал" hint={aiKeyErrorText(error)} onRetry={() => void load()} />}
      {state === "ready" && items.length === 0 && <EmptyState title="Нет данных">Записей по этому условию пока нет.</EmptyState>}
      {state === "ready" && items.length > 0 && (
        <div className="table-wrap">
          <table className="t">
            <thead>
              <tr>
                <th>Когда</th>
                <th>Кто</th>
                <th>Что</th>
                <th>Подробности</th>
              </tr>
            </thead>
            <tbody>
              {items.map((e) => (
                <tr key={e.id}>
                  <td className="nowrap">{fmtDateTime(e.at)}</td>
                  <td>
                    {e.actor_name ?? "нет данных"} <span className="faint small">({ROLE_LABEL[e.actor_role] ?? e.actor_role})</span>
                  </td>
                  <td>
                    {ACTION_LABEL[e.action] ?? e.action}
                    <div className="faint small mono">{e.action}</div>
                  </td>
                  <td className="small">{detailText(e.detail, e.action)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {error !== null && state === "ready" && <Banner kind="crit">{aiKeyErrorText(error)}</Banner>}
      {state === "ready" && next && (
        <div>
          <button className="btn" disabled={more} onClick={() => void load(next)}>
            {more ? "Загружаем…" : "Показать более старые"}
          </button>
        </div>
      )}
    </div>
  );
}
