import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import type { AdminClientCard, AdminClientDup } from "../../api/types";
import type { StaffName } from "../clientAddTypes";
import { Badge, fmtDate } from "../../ui/kit";
import { domainOf, loginText, OWNER_STATE, publishLabel, SOURCE, SOURCE_KEYS, STAGE, STATE } from "./view";

/**
 * Контакт для связи по клиенту и возможные дубли (поручение владельца 18.12, п. 1-2; решение 949).
 * Контакт (имя, почта, телефон) задает админ с разделом «Клиенты»: это не способ входа и не подтверждается кодом.
 * Почту для входа владелец меняет только сам, кодом из письма в «Настройках».
 */

const CONTACT_ERRORS: Record<string, string> = {
  bad_name: "Имя: только имя, без адресов и ссылок, до 200 знаков.",
  bad_email: "Почта записана с ошибкой.",
  bad_phone: "Телефон: цифры, пробелы, плюс в начале, скобки и дефис; не меньше 5 цифр.",
  referrer_unavailable: "Этого сотрудника больше нет в списке. Выберите другого.",
  client_deleted: "Данные клиента удалены: контакт не сохраняется.",
};

export function ContactsEditor({ c, onChanged }: { c: AdminClientCard; onChanged: () => void }) {
  const api = useApi();
  const k = c.contacts;
  const [open, setOpen] = useState(false);
  const [name, setName] = useState(k?.name ?? "");
  const [email, setEmail] = useState(k?.email ?? "");
  const [phone, setPhone] = useState(k?.phone ?? "");
  const [referrer, setReferrer] = useState(c.referred_by?.id ?? "");
  const [staff, setStaff] = useState<StaffName[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!open) return;
    let live = true;
    api.getClientForm().then((f) => live && setStaff(f.staff)).catch(() => live && setStaff(null)); // без списка остальные поля правятся как прежде
    return () => { live = false; };
  }, [api, open]);
  const [copied, setCopied] = useState(false);

  function start() {
    // поля заново из сохраненного контакта: после «Отмены» набранное не выглядит сохраненным
    setName(k?.name ?? "");
    setEmail(k?.email ?? "");
    setPhone(k?.phone ?? "");
    setReferrer(c.referred_by?.id ?? "");
    setError(null);
    setOpen(true);
  }

  async function save() {
    // шлем только измененные поля: правку другого админа в нетронутом поле не затираем прежним значением
    const patch: Partial<Record<"name" | "email" | "phone" | "referred_by", string | null>> = {};
    const typed = { name, email, phone };
    for (const f of ["name", "email", "phone"] as const) {
      const v = typed[f].trim() || null;
      if (v !== (k?.[f] ?? null)) patch[f] = v;
    }
    if (referrer !== (c.referred_by?.id ?? "")) patch.referred_by = referrer || null;
    if (Object.keys(patch).length === 0) {
      setOpen(false);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api.setClientContacts(c.id, patch);
      setOpen(false);
      onChanged();
    } catch (e) {
      const code = (e as { code?: string }).code ?? "";
      setError(CONTACT_ERRORS[code] ?? "Не удалось сохранить. Попробуйте еще раз.");
    } finally {
      setBusy(false);
    }
  }
  async function copyAll() {
    const text = [c.name, k?.name, k?.email, k?.phone, c.site?.url].filter(Boolean).join("\n");
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  if (open) {
    return (
      <form
        className="stack cl-tight"
        aria-label="Контакт для связи"
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <b>Контакт для связи</b>
        <p className="xs muted">Для связи по работе с клиентом. Это не вход в кабинет: почта здесь не подтверждается. Пустое поле стирает значение.</p>
        <label className="stack cl-tight">
          <span className="small">Имя контактного лица</span>
          <input value={name} maxLength={200} autoComplete="off" onChange={(e) => setName(e.target.value)} />
        </label>
        <label className="stack cl-tight">
          <span className="small">Контактная почта</span>
          <input type="email" value={email} maxLength={254} autoComplete="off" onChange={(e) => setEmail(e.target.value)} />
        </label>
        <label className="stack cl-tight">
          <span className="small">Телефон</span>
          <input type="tel" value={phone} maxLength={32} autoComplete="off" onChange={(e) => setPhone(e.target.value)} />
        </label>
        {staff && (
          <label className="stack cl-tight">
            <span className="small">Кто привел клиента</span>
            <select className="input" value={referrer} onChange={(e) => setReferrer(e.target.value)}>
              <option value="">Не указан</option>
              {c.referred_by && !staff.some((s) => s.id === c.referred_by!.id) && <option value={c.referred_by.id}>{c.referred_by.name}</option>}
              {staff.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
          </label>
        )}
        {error && <p className="small" role="alert">{error}</p>}
        <div className="row">
          <button className="btn primary sm" type="submit" disabled={busy}>{busy ? "Сохраняем" : "Сохранить"}</button>
          <button className="btn ghost sm" type="button" disabled={busy} onClick={() => setOpen(false)}>Отмена</button>
        </div>
      </form>
    );
  }
  return (
    <div className="stack cl-tight" aria-label="Контакт для связи">
      <dl className="kv">
        <dt>Контактное лицо</dt>
        <dd>{k?.name ?? <span className="muted">не указано</span>}</dd>
        <dt>Контактная почта</dt>
        <dd>{k?.email ? <span className="cl-email" title={k.email}>{k.email}</span> : <span className="muted">не указана</span>}</dd>
        <dt>Телефон</dt>
        <dd>{k?.phone ?? <span className="muted">не указан</span>}</dd>
        {c.referred_by && <><dt>Кто привел</dt><dd>{c.referred_by.name}</dd></>}
      </dl>
      <div className="row">
        <button className="btn sm" onClick={start}>{k ? "Изменить контакт" : "Добавить контакт"}</button>
        {k && <button className="btn ghost sm" onClick={() => void copyAll()}>{copied ? "Скопировано" : "Скопировать контакты"}</button>}
        {k?.updated_at && <span className="xs muted">Изменен {fmtDate(k.updated_at)}</span>}
      </div>
    </div>
  );
}

/**
 * Возможный дубль: тот же сайт у другого клиента. Ничего не объединяется и не удаляется автоматически: одна компания
 * может законно вести сайт из двух аккаунтов. Здесь факты для выбора основного клиента и безопасный порядок действий.
 */
export function Duplicates({ c }: { c: AdminClientCard }) {
  const rows = c.duplicates ?? [];
  return (
    <div className="stack" id="dups">
      <p className="small">
        Сайт {domainOf(c.site?.url ?? null) ?? ""} есть еще у {rows.length - 1 === 1 ? "одного клиента" : `${rows.length - 1} клиентов`}. Если источники подключены у обоих, одни и те же
        числа собираются дважды, а публикация на сайт может идти из двух мест. Ничего не объединяется и не удаляется само.
      </p>
      <div className="table-wrap">
        <table className="t cl-dups">
          <caption className="sr-only">Сравнение клиентов с одним сайтом</caption>
          <thead>
            <tr>
              <th>Клиент</th>
              <th>Владелец</th>
              <th>Подключено</th>
              <th>Данные и работа</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((d) => (
              <DupRow key={d.id} d={d} self={d.id === c.id} />
            ))}
          </tbody>
        </table>
      </div>
      <details>
        <summary className="small">Как решить</summary>
        <ol className="small cl-steps">
          <li>Выберите основного клиента: обычно тот, где реальный владелец сайта, больше истории чисел, статьи и тариф.</li>
          <li>Подтвердите выбор у владельца сайта. По совпадению адреса или домена клиентов не объединяем.</li>
          <li>Второго клиента сначала остановите без потери данных: его владелец нажимает «Отключить сайт» в своем кабинете или вы ставите публикации на паузу. Это отменяется одной кнопкой.</li>
          <li>Удалять второго клиента можно только по заявке владельца штатной процедурой удаления данных: это необратимо.</li>
        </ol>
      </details>
    </div>
  );
}

function DupRow({ d, self }: { d: AdminClientDup; self: boolean }) {
  const o = d.owner;
  return (
    <tr>
      <td>
        <span className="stack cl-tight">
          {self ? <b>{d.name}</b> : <Link to={`/admin/clients/${d.id}`}>{d.name}</Link>}
          <span className="xs muted">{self ? "этот клиент · " : ""}создан {fmtDate(d.created_at)}</span>
          {d.site_off && <Badge tone="warn">Сайт отключен</Badge>}
        </span>
      </td>
      <td>
        <span className="stack cl-tight">
          <span>{o ? `Вход: ${loginText(o.login_methods)}` : "Людей нет"}</span>
          {o && <span className="xs muted">{OWNER_STATE[o.email_state].label}{o.is_staff ? " · сотрудник Echo AI" : ""}{o.members > 1 ? ` · людей ${o.members}` : ""}</span>}
          <span className="xs muted">{o?.last_activity_at ? `Был ${fmtDate(o.last_activity_at)}` : "Не входил"}</span>
        </span>
      </td>
      <td>
        <span className="stack cl-tight">
          <span className="xs">{STAGE[d.stage].label}</span>
          <span className="xs muted">{SOURCE_KEYS.map((k) => `${SOURCE[k].short}: ${STATE[d.sources[k]].label.toLowerCase()}`).join(", ")}</span>
          <span className="xs muted">Публикация: {publishLabel(d.publish).label.toLowerCase()}</span>
        </span>
      </td>
      <td>
        <span className="stack cl-tight xs">
          <span>Дней истории чисел: {d.history_days}</span>
          <span>Статей: {d.articles}, вышло: {d.published}</span>
          <span>Анкета: {d.brief ? "есть" : "нет"} · Тариф: {d.plan?.title ?? "не назначен"}</span>
        </span>
      </td>
    </tr>
  );
}
