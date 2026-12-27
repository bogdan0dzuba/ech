import { useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type OrganizationData } from "../api/types";
import { Banner, EmptyState, ErrorState, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import { fmtDateTime, isAdminOnly, isReauth, isSectionClosed } from "./aiKeysModel";
import { fmtDay, fmtMoney, paymentErrorText } from "./paymentsModel";
import { ActionError } from "./Totp";
import { REAUTH_TEXT } from "./totpModel";
import { isSiteName, readableSite } from "../domain";

type Project = OrganizationData["projects"][number];
type Edit = { project: Project; target: string };
type Rename = { id: string; previous: string; version: string | null; label: string };

function totals(label: string, id: string, projects: Project[]) {
  const active = projects.filter((p) => p.active);
  const priced = active.filter((p) => p.mrr_minor != null);
  return {
    id, label, sites: projects.length, covered_today: projects.filter((p) => p.covered).length,
    version: undefined as string | null | undefined,
    price_missing: active.length - priced.length,
    mrr_minor: priced.length ? priced.reduce((sum, p) => sum + p.mrr_minor!, 0) : null,
  };
}

function message(error: unknown) {
  if (isReauth(error)) return REAUTH_TEXT;
  if (error instanceof ApiRequestError) {
    switch (error.code) {
      case "organization_changed":
      case "organization_not_found":
      case "project_not_found":
        return "Состав изменился. Обновите список и еще раз проверьте выбранный проект.";
      case "organization_exists":
        return "Такая метка уже есть. Выберите организацию из списка или задайте другую метку.";
      case "organization_label_changed":
        return "Метка изменилась. Обновите список и начните переименование заново.";
      case "organization_label_unchanged":
        return "Метка не изменилась.";
      case "invalid_organization_label":
        return "Начните с буквы. Допускаются буквы, пробелы, дефисы и не более четырех цифр.";
      case "organization_unchanged":
        return "Проект уже в этой группе.";
    }
  }
  return paymentErrorText(error);
}

function Panel({ initial, reload }: { initial: OrganizationData; reload: () => void }) {
  const api = useApi();
  const [saved, setSaved] = useState<{ source: OrganizationData; value: OrganizationData } | null>(null);
  const data = saved?.source === initial ? saved.value : initial;
  const [label, setLabel] = useState("");
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("all");
  const [edit, setEdit] = useState<Edit | null>(null);
  const [rename, setRename] = useState<Rename | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState("");

  if (isAdminOnly(error)) return <AdminOnlyNotice />;
  if (isSectionClosed(error)) return <SectionClosedNotice />;

  const names = new Map(data.organizations.map((o) => [o.id, o.label]));
  const company = (id: string | null) => id ? names.get(id) ?? "Нет данных" : "Без организации";
  const query = search.trim().toLowerCase();
  const visible = data.projects.filter((p) =>
    (filter === "all" || (filter === "none" ? !p.organization_id : p.organization_id === filter)) &&
    [p.name, p.site_url, p.slug].some((s) => s?.toLowerCase().includes(query)));
  const unassigned = totals("Без подтвержденной организации", "none", data.projects.filter((p) => !p.organization_id));
  const groups = [...data.organizations, ...(unassigned.sites ? [unassigned] : []), totals("Все сайты", "all", data.projects)];
  const histories = new Map<string, OrganizationData["history"]>();
  for (const event of data.history) {
    const entries = histories.get(event.client_id) ?? [];
    entries.push(event);
    histories.set(event.client_id, entries);
  }
  const paid = data.organizations.filter((o) => o.covered_today > 0).length;

  async function save(change: Edit | null) {
    if (busy || rename || (!change && edit)) return;
    setBusy(true);
    setError(null);
    setNotice("");
    try {
      const updated = change
        ? await api.setOrganization(change.project.id, {
            organization_id: change.target || null,
            expected_link_id: change.project.link_id,
            confirmed: true,
          })
        : await api.createOrganization(label.trim());
      setSaved({ source: initial, value: updated });
      if (change) {
        setEdit(null);
        setNotice("Состав изменен. Договор, оплата и доступ к проекту сохранены.");
      } else {
        setLabel("");
        setNotice("Организация создана. Выберите ее в строке нужного проекта.");
      }
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }

  async function saveRename() {
    if (busy || !rename) return;
    setBusy(true);
    setError(null);
    setNotice("");
    try {
      const updated = await api.renameOrganization(rename.id, { label: rename.label.trim(), expected_version: rename.version });
      setSaved({ source: initial, value: updated });
      setRename(null);
      setNotice("Метка изменена. Связи проектов, договоры и платежи сохранены.");
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack-lg">
      <PageHead title="Организации" sub="Объединяйте сайты одной организации для финансовых отчетов. Каждый сайт сохраняет свой договор, оплату и права доступа." />
      <section className="card stack">
        <h2>Организации на {fmtDay(data.today)}</h2>
        <p>Платящих организаций — {paid}. Оплаченных сайтов без подтвержденной организации — {unassigned.covered_today}.</p>
        {unassigned.covered_today > 0 && <Banner kind="warn">Число организаций неполное. Сайты без организации учитываются в общей сумме договоров.</Banner>}
        {(data.organizations.length > 0 || data.projects.length > 0) && (
          <div className="table-wrap cards-sm">
            <table className="t t-cards">
              <thead><tr><th>Организация</th><th>Всего сайтов</th><th>Оплачено</th><th>Договоры в месяц</th></tr></thead>
              <tbody>
                {groups.map((o) => (
                  <tr key={o.id}>
                    <td className="card-title" data-label="Организация" style={{ overflowWrap: "anywhere" }}>
                      <a href="#org-projects" onClick={(event) => {
                        if (busy) { event.preventDefault(); return; }
                        setFilter(o.id);
                        setSearch("");
                        setEdit(null);
                        setError(null);
                      }}>{o.label}</a>
                      {data.organizations.some((group) => group.id === o.id) && (
                        <div><button type="button" className="btn ghost sm" disabled={busy || !!edit || o.version === undefined}
                          aria-label={`Переименовать ${o.label}`} onClick={() => {
                            setRename({ id: o.id, previous: o.label, version: o.version ?? null, label: o.label });
                            setError(null);
                            setNotice("");
                          }}>Переименовать</button></div>
                      )}
                    </td>
                    <td data-label="Всего сайтов">{o.sites}</td>
                    <td data-label="Оплачено">{o.covered_today}</td>
                    <td data-label="Договоры в месяц">
                      {o.mrr_minor != null ? fmtMoney(o.mrr_minor, "RUB") : o.price_missing ? "Нет данных" : "Нет действующих договоров"}
                      {o.price_missing > 0 && <div className="xs muted">Без цены — {o.price_missing}</div>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <p className="small muted">В сумму входят месячные цены действующих платных договоров, включая ожидающие оплаты. Сайты без цены в сумму не входят. Каждый оплаченный сайт учитывается один раз.</p>
        <form className="row" style={{ flexWrap: "wrap" }} onSubmit={(e) => { e.preventDefault(); void save(null); }}>
          <div className="field" style={{ minWidth: 0 }}>
            <label htmlFor="org-name">Метка организации</label>
            <input id="org-name" className="input" minLength={2} maxLength={48} autoComplete="off" disabled={busy}
              aria-describedby="org-hint" placeholder="Например, Кедр-2" value={label} onChange={(e) => setLabel(e.target.value)} />
            <span className="hint" id="org-hint">От 2 до 48 знаков. Не указывайте ФИО, имена, контакты и реквизиты.</span>
          </div>
          <button type="submit" className="btn" disabled={busy || !!edit || !!rename || label.trim().length < 2}>Создать организацию</button>
        </form>
        {rename && <form className="stack" onSubmit={(event) => { event.preventDefault(); void saveRename(); }}>
          <p>Переименование изменит метку во всех отчетах и истории связей. Состав и условия проектов не изменятся.</p>
          <label>Новая метка для {rename.previous}
            <input className="input" minLength={2} maxLength={48} autoComplete="off" required disabled={busy}
              value={rename.label} onChange={(event) => setRename({ ...rename, label: event.target.value })} />
          </label>
          <p className="hint">Не указывайте ФИО, имена, контакты и реквизиты.</p>
          <div className="row">
            <button type="submit" className="btn primary sm" disabled={busy || (error instanceof ApiRequestError && error.code === "organization_label_changed") || rename.label.trim().length < 2 || rename.label.trim() === rename.previous}>Сохранить метку</button>
            <button type="button" className="btn ghost sm" disabled={busy} onClick={() => { setRename(null); setError(null); }}>Отменить переименование</button>
          </div>
        </form>}
        {edit && label.trim() && <p className="small muted">Сначала подтвердите или отмените изменение связи с проектом.</p>}
        {!edit && <ActionError error={error ? message(error) : null} onReauthDone={() => setError(null)} />}
        {notice && <span role="status">{notice}</span>}
      </section>

      <section id="org-projects" className="stack" aria-label="Состав организаций">
        <div className="row" style={{ flexWrap: "wrap" }}>
          <h2>Сайты</h2>
          <button type="button" className="btn sm" disabled={busy} onClick={() => { setRename(null); setError(null); reload(); }}>Обновить список</button>
        </div>
        <div className="row" style={{ flexWrap: "wrap" }}>
          <label style={{ minWidth: 0 }}>Найти сайт
            <input className="input" type="search" value={search} disabled={busy} placeholder="Название или домен"
              onChange={(e) => { setSearch(e.target.value); setEdit(null); setError(null); }} />
          </label>
          <label style={{ minWidth: 0 }}>Показать
            <select className="input" value={filter} disabled={busy} style={{ maxWidth: "100%" }}
              onChange={(e) => { setFilter(e.target.value); setEdit(null); setError(null); }}>
              <option value="all">Все сайты</option>
              <option value="none">Без организации</option>
              {data.organizations.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
            </select>
          </label>
        </div>
        {!visible.length ? <EmptyState title="Нет сайтов">По этим условиям нет внешних проектов.</EmptyState> : (
          <div className="table-wrap cards">
            <table className="t t-cards">
              <thead><tr><th>Проект</th><th>Договор и оплата</th><th>Организация</th></tr></thead>
              <tbody>
                {visible.map((p) => {
                  const draft = edit?.project.id === p.id ? edit : null;
                  const previous = p.organization_id ?? "";

                  const history = histories.get(p.id) ?? [];
                  return (
                    <tr key={p.id}>
                      <td className="card-title" data-label="Проект" style={{ overflowWrap: "anywhere" }}>
                        <strong>{p.name}</strong>
                        <div className="small muted">{isSiteName(p.name, p.site_url) ? "" : `${readableSite(p.site_url) ?? "Адрес не указан"} · `}{p.slug}</div>
                        {!!history.length && (
                          <details>
                            <summary>История связей</summary>
                            {history.map((h) => (
                              <p className="small" key={h.started_at}>
                                {company(h.organization_id)} · {fmtDateTime(h.started_at)} — {h.ended_at ? fmtDateTime(h.ended_at) : "по настоящее время"}
                              </p>
                            ))}
                          </details>
                        )}
                      </td>
                      <td data-label="Договор и оплата">
                        {!p.active ? "Нет действующего договора" : <>
                          {p.mrr_minor == null ? "Цена не задана" : fmtMoney(p.mrr_minor, "RUB") + " в месяц"}
                          <div className="small muted">{p.covered ? "Оплачено на сегодня" : "Нет покрытия на сегодня"}</div>
                        </>}
                      </td>
                      <td data-label="Организация" style={{ overflowWrap: "anywhere" }}>
                        <select className="input" aria-label={"Организация для " + p.slug} style={{ maxWidth: "100%", minWidth: 0 }}
                          value={draft?.target ?? previous} disabled={busy || !!rename || !data.organizations.length}
                          onChange={(e) => {
                            setEdit(e.target.value === previous ? null : { project: p, target: e.target.value });
                            setNotice("");
                            setError(null);
                          }}>
                          <option value="">Без организации</option>
                          {data.organizations.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
                        </select>
                        {draft && draft.target !== previous && (
                          <div className="stack" style={{ marginTop: 8 }}>
                            <span className="small" aria-live="polite">{company(previous)} → {company(draft.target)}</span>
                            <span className="small muted">Проверьте проект и организацию. Изменится только группировка в отчетах.</span>
                            <button type="button" className="btn primary sm" disabled={busy} onClick={() => void save(draft)}>
                              {draft.target ? previous ? "Подтвердить перенос" : "Подтвердить привязку" : "Подтвердить отвязку"}
                            </button>
                            <button type="button" className="btn ghost sm" disabled={busy} onClick={() => { setEdit(null); setError(null); }}>Отмена</button>
                            <ActionError error={error ? message(error) : null} onReauthDone={() => setError(null)} />
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}

export default function Organizations() {
  const api = useApi();
  const q = useAsync(() => api.listOrganizations(), [api]);
  if (q.status === "loading") return <LoadingBlock rows={3} label="Загружаем организации" />;
  if (q.status === "error") {
    if (isAdminOnly(q.error)) return <AdminOnlyNotice />;
    if (isSectionClosed(q.error)) return <SectionClosedNotice />;
    return <ErrorState title="Не удалось загрузить организации" hint={message(q.error)} onRetry={q.retry} />;
  }
  return <Panel initial={q.data} reload={q.retry} />;
}
