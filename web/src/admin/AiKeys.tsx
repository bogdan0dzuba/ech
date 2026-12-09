import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { useApi } from "../api/context";
import { beginLogin } from "../auth/login";
import type { AiKey } from "../api/types";
import { AdminBadge, Badge, Banner, EmptyState, ErrorState, LoadingBlock, PageHead, toast } from "../ui/kit";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import {
  aiKeyErrorText,
  buildCreate,
  buildPatch,
  checkErrorText,
  emptyForm,
  fmtDateTime,
  formFrom,
  isAdminOnly,
  isSectionClosed,
  isReauth,
  REAUTH_TEXT,
  validateForm,
  yesNo,
  type FormErrors,
  type FormValues,
} from "./aiKeys";

type Load = { status: "loading" } | { status: "error"; error: unknown } | { status: "ready" };
type Notice = { kind: "info" | "warn" | "crit"; text: string };

/** Форма добавления и изменения. Значение ключа живет только здесь, пока человек его вводит; после сохранения форма пересоздается. */
function KeyForm({
  original,
  models,
  first,
  busy,
  error,
  onSubmit,
  onCancel,
}: {
  original: AiKey | null;
  models: string[];
  first: boolean;
  busy: boolean;
  error: string | null;
  onSubmit: (v: FormValues) => void;
  onCancel?: () => void;
}) {
  const [v, setV] = useState<FormValues>(() => (original ? formFrom(original) : emptyForm(first)));
  const [errors, setErrors] = useState<FormErrors>({});
  const uid = original?.id ?? "new";
  const set = <K extends keyof FormValues>(k: K, val: FormValues[K]) => {
    setV((x) => ({ ...x, [k]: val }));
    setErrors((x) => ({ ...x, [k]: undefined }));
  };

  const submit = (ev: FormEvent) => {
    ev.preventDefault();
    const e = validateForm(v, original);
    if (original && !e.name && !e.base_url && !e.model && !e.key && Object.keys(buildPatch(original, v)).length === 0) e.form = "Ничего не изменено.";
    setErrors(e);
    if (Object.values(e).some(Boolean)) return;
    onSubmit(v);
  };

  const listId = `models-${uid}`;
  return (
    <form className="stack" onSubmit={submit} noValidate aria-label={original ? `Изменить ключ «${original.name}»` : "Добавить ключ"}>
      <div className="field">
        <label htmlFor={`k-name-${uid}`}>Название</label>
        <input id={`k-name-${uid}`} className={`input ${errors.name ? "invalid" : ""}`} value={v.name} onChange={(e) => set("name", e.target.value)} maxLength={64} autoComplete="off" />
        {errors.name && <span className="error-text">{errors.name}</span>}
      </div>
      <div className="field">
        <label htmlFor={`k-url-${uid}`}>Адрес API (base_url)</label>
        <input
          id={`k-url-${uid}`}
          className={`input ${errors.base_url ? "invalid" : ""}`}
          value={v.base_url}
          onChange={(e) => set("base_url", e.target.value)}
          placeholder="https://api-llm.beget.com/v1"
          inputMode="url"
          autoComplete="off"
          spellCheck={false}
          aria-describedby={`k-url-h-${uid}`}
        />
        <span id={`k-url-h-${uid}`} className="hint">
          Например https://api-llm.beget.com/v1. Обычно адрес оканчивается на /v1.
        </span>
        {errors.base_url && <span className="error-text">{errors.base_url}</span>}
      </div>
      <div className="field">
        <label htmlFor={`k-model-${uid}`}>Модель</label>
        <input
          id={`k-model-${uid}`}
          className={`input ${errors.model ? "invalid" : ""}`}
          value={v.model}
          onChange={(e) => set("model", e.target.value)}
          list={models.length ? listId : undefined}
          autoComplete="off"
          spellCheck={false}
          aria-describedby={`k-model-h-${uid}`}
        />
        {models.length > 0 && (
          <datalist id={listId}>
            {models.map((m) => (
              <option key={m} value={m} />
            ))}
          </datalist>
        )}
        <span id={`k-model-h-${uid}`} className="hint">
          {models.length > 0 ? `Начните вводить: подскажем из списка шлюза (моделей: ${models.length}).` : "Список моделей шлюза появится после проверки ключа."}
        </span>
        {errors.model && <span className="error-text">{errors.model}</span>}
      </div>
      <div className="field">
        <label htmlFor={`k-key-${uid}`}>Ключ</label>
        <input
          id={`k-key-${uid}`}
          type="password"
          className={`input ${errors.key ? "invalid" : ""}`}
          value={v.key}
          onChange={(e) => set("key", e.target.value)}
          autoComplete="new-password" /* off Chrome игнорирует и предлагает сохранить ключ в менеджер паролей */
          spellCheck={false}
          data-lpignore="true"
          data-1p-ignore="true"
          placeholder={original ? "оставьте пустым, чтобы не менять ключ" : ""}
          aria-describedby={`k-key-h-${uid}`}
          aria-invalid={errors.key ? true : undefined}
        />
        <span id={`k-key-h-${uid}`} className="hint">
          {original ? "Оставьте пустым, чтобы не менять ключ. При смене адреса ключ нужно вставить заново." : "После сохранения ключ больше не показывается: останется только маска."}
        </span>
        {errors.key && <span className="error-text">{errors.key}</span>}
      </div>
      <label className="check-row">
        <input
          type="checkbox"
          checked={v.is_primary}
          disabled={!!original?.is_primary}
          onChange={(e) => set("is_primary", e.target.checked)}
        />
        <span>{original?.is_primary ? "Основной (чтобы снять, отметьте основным другой ключ)" : "Основной"}</span>
      </label>
      {errors.form && <span className="error-text">{errors.form}</span>}
      {error && <Banner kind="crit">{error}</Banner>}
      <div className="row">
        <button type="submit" className="btn admin" disabled={busy}>
          {busy ? "Сохраняем…" : original ? "Сохранить и проверить" : "Добавить и проверить"}
        </button>
        {onCancel && (
          <button type="button" className="btn ghost" onClick={onCancel} disabled={busy}>
            Отмена
          </button>
        )}
      </div>
    </form>
  );
}

function statusView(k: AiKey): { tone: "ok" | "warn" | "crit" | undefined; label: string } {
  if (k.status === "ok") return { tone: "ok", label: "Ок" };
  if (k.status === "failed") return { tone: "crit", label: "Ошибка" };
  if (k.status === "unverified") return { tone: "warn", label: "Ключ не подтвержден" };
  return { tone: undefined, label: "Не проверен" };
}

/** canEdit: менять ключи может только суперадмин. Админ видит список и может нажать «Проверить» (сервер на изменения отвечает 403 super_admin_only). */
export default function AiKeys({ canEdit = true }: { canEdit?: boolean }) {
  const api = useApi();
  const [load, setLoad] = useState<Load>({ status: "loading" });
  const [items, setItems] = useState<AiKey[]>([]);
  const [reauth, setReauth] = useState(false);
  const [reauthError, setReauthError] = useState<string | null>(null);
  const [models, setModels] = useState<Record<string, string[]>>({});
  const [editId, setEditId] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [formNonce, setFormNonce] = useState(0);
  const [formError, setFormError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [checking, setChecking] = useState<string | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const fetchList = useCallback(async () => {
    const r = await api.listAiKeys();
    if (!alive.current) return;
    setItems(r.items);
    // fresh_until пуст или уже прошел: изменения потребуют повторного входа.
    setReauth(r.fresh_until === null || !(Date.parse(r.fresh_until) > Date.now()));
  }, [api]);

  const reload = useCallback(() => {
    setLoad({ status: "loading" });
    fetchList().then(
      () => alive.current && setLoad({ status: "ready" }),
      (error) => alive.current && setLoad({ status: "error", error }),
    );
  }, [fetchList]);
  useEffect(reload, [reload]);

  /** Ошибка действия: нужен повторный вход покажет плашку с кнопкой, остальное текстом. */
  const failure = (e: unknown): string | null => {
    if (isReauth(e)) {
      setReauth(true);
      return null;
    }
    return aiKeyErrorText(e);
  };

  async function runCheck(id: string, afterSave: boolean) {
    setChecking(id);
    try {
      const r = await api.checkAiKey(id);
      if (!alive.current) return;
      setItems((xs) => xs.map((x) => (x.id === id ? r.item : x)));
      setModels((m) => ({ ...m, [id]: r.models }));
      const name = `«${r.item.name}»`;
      if (r.item.status === "ok") {
        setNotice(
          r.item.model_found === false
            ? { kind: "warn", text: `Шлюз ответил (${name}), но модели «${r.item.model}» в его списке нет. Нажмите «Изменить» и выберите модель из списка.` }
            : { kind: "info", text: `Проверка прошла (${name}). Модель в списке шлюза: ${yesNo(r.item.model_found)}.` },
        );
      } else if (r.item.status === "failed") {
        setNotice({ kind: "crit", text: `Проверка ${name} не прошла. ${checkErrorText(r.item.check_error)}` });
      } else {
        setNotice({ kind: "warn", text: `Проверка ${name} не дала результата: нет данных.` });
      }
    } catch (e) {
      if (!alive.current) return;
      const text = failure(e);
      if (text) setNotice({ kind: "crit", text: `${afterSave ? "Ключ сохранен, но проверить его не удалось. " : ""}${text}` });
    } finally {
      if (alive.current) setChecking(null);
    }
  }

  async function save(v: FormValues, original: AiKey | null) {
    setSaving(true);
    setFormError(null);
    setNotice(null);
    let saved: AiKey;
    try {
      saved = original ? await api.updateAiKey(original.id, buildPatch(original, v)) : await api.createAiKey(buildCreate(v));
    } catch (e) {
      if (!alive.current) return;
      setFormError(failure(e));
      setSaving(false);
      return;
    }
    if (!alive.current) return;
    // Форма пересоздается: введенный ключ из состояния React исчезает.
    setReauth(false);
    setItems((xs) => {
      const rest = original ? xs.map((x) => (x.id === saved.id ? saved : x)) : [...xs, saved];
      return saved.is_primary ? rest.map((x) => ({ ...x, is_primary: x.id === saved.id })) : rest;
    });
    setEditId(null);
    setAdding(false);
    setFormNonce((n) => n + 1);
    setSaving(false);
    await runCheck(saved.id, true);
  }

  async function remove(id: string) {
    setDeleting(true);
    try {
      await api.deleteAiKey(id);
      if (!alive.current) return;
      setReauth(false);
      setItems((xs) => xs.filter((x) => x.id !== id));
      setConfirmId(null);
      toast("Ключ удален");
      // Основным могли назначить другой ключ: берем актуальный список с сервера.
      void fetchList().catch(() => {});
    } catch (e) {
      if (!alive.current) return;
      const text = failure(e);
      setConfirmId(null);
      if (text) setNotice({ kind: "crit", text });
    } finally {
      if (alive.current) setDeleting(false);
    }
  }

  const relogin = async () => {
    setReauthError(null);
    try {
      await beginLogin(api);
    } catch (e) {
      setReauthError(aiKeyErrorText(e));
    }
  };

  const openEdit = (id: string) => {
    setEditId(id);
    setAdding(false);
    setFormError(null);
    setConfirmId(null);
    setFormNonce((n) => n + 1);
  };
  const openAdd = () => {
    setAdding(true);
    setEditId(null);
    setFormError(null);
    setFormNonce((n) => n + 1);
  };
  const closeForm = () => {
    setEditId(null);
    setAdding(false);
    setFormError(null);
    setFormNonce((n) => n + 1);
  };

  const head = (
    <PageHead
      title="Ключи ИИ"
      sub="Ключ OpenAI-совместимого шлюза ИИ хранится на сервере зашифрованным. После сохранения его не видно никому, даже администратору: чтобы заменить ключ, вставьте новый."
    >
      <AdminBadge />
    </PageHead>
  );

  if (load.status === "loading") {
    return (
      <div className="admin-page stack-lg">
        {head}
        <LoadingBlock rows={3} label="Загружаем ключи" />
      </div>
    );
  }
  if (load.status === "error") {
    if (isAdminOnly(load.error)) return <AdminOnlyNotice />;
    if (isSectionClosed(load.error)) return <SectionClosedNotice />;
    return (
      <div className="admin-page stack-lg">
        {head}
        <ErrorState title="Не удалось загрузить ключи" hint={aiKeyErrorText(load.error)} onRetry={reload} />
      </div>
    );
  }

  const showCreate = canEdit && (items.length === 0 || adding);
  return (
    <div className="admin-page stack-lg">
      {head}
      {!canEdit && <Banner kind="info">Менять ключи может только суперадмин.</Banner>}
      {canEdit && reauth && (
        <Banner kind="admin">
          <b>{REAUTH_TEXT}</b> Для безопасности менять ключи можно только сразу после входа. После входа вернитесь в этот раздел.
          <span className="row" style={{ marginTop: 10 }}>
            <button className="btn admin sm" onClick={() => void relogin()}>
              Войти заново
            </button>
          </span>
          {reauthError && <span className="error-text">{reauthError}</span>}
        </Banner>
      )}
      {notice && <Banner kind={notice.kind}>{notice.text}</Banner>}

      {items.length === 0 ? (
        <EmptyState title="Ключей пока нет">{canEdit ? "Добавьте ключ шлюза ИИ: после сохранения мы сразу проверим его." : "Ключ добавляет суперадмин."}</EmptyState>
      ) : (
        <ul className="stack" style={{ listStyle: "none", margin: 0, padding: 0 }} aria-label="Ключи ИИ">
          {items.map((k) => {
            const st = statusView(k);
            const editing = editId === k.id;
            return (
              <li key={k.id}>
                <article className="card stack" aria-labelledby={`k-h-${k.id}`}>
                  <div className="panel-title" style={{ marginBottom: 0 }}>
                    <h2 id={`k-h-${k.id}`}>{k.name}</h2>
                    <span className="row" style={{ gap: 8 }}>
                      {k.is_primary && <Badge tone="accent">Основной</Badge>}
                      <Badge tone={st.tone}>{st.label}</Badge>
                    </span>
                  </div>
                  <dl className="kv small">
                    <dt>Адрес API</dt>
                    <dd className="mono">{k.base_url || "нет данных"}</dd>
                    <dt>Модель</dt>
                    <dd className="mono">{k.model || "нет данных"}</dd>
                    <dt>Ключ</dt>
                    <dd>{k.key_hint ? <span className="mono">{k.key_hint}</span> : "скрыт (ключ короткий, маски нет)"}</dd>
                    <dt>Проверка</dt>
                    <dd>
                      {k.status === "ok" && `ок, ${fmtDateTime(k.checked_at)}`}
                      {k.status === "failed" && `ошибка, ${fmtDateTime(k.checked_at)}: ${checkErrorText(k.check_error)}`}
                      {k.status === "unverified" && `адрес отвечает, ${fmtDateTime(k.checked_at)}: ${checkErrorText(k.check_error)}`}
                      {k.status === "unchecked" && "не проверен"}
                    </dd>
                    <dt>Модель есть в списке шлюза</dt>
                    <dd>{yesNo(k.model_found)}</dd>
                    <dt>Моделей у шлюза</dt>
                    <dd>{k.models_count === null ? "нет данных" : k.models_count}</dd>
                    <dt>Изменен</dt>
                    <dd>
                      {fmtDateTime(k.updated_at)}
                      {k.updated_by ? `, ${k.updated_by}` : ""}
                    </dd>
                  </dl>
                  {canEdit && confirmId === k.id ? (
                    <Banner kind="warn">
                      <b>Удалить ключ «{k.name}»?</b> Он будет стерт на сервере, вернуть его нельзя: понадобится вставить ключ заново.
                      <span className="row" style={{ marginTop: 10 }}>
                        <button className="btn danger sm" onClick={() => void remove(k.id)} disabled={deleting}>
                          {deleting ? "Удаляем…" : "Да, удалить"}
                        </button>
                        <button className="btn ghost sm" onClick={() => setConfirmId(null)} disabled={deleting}>
                          Не удалять
                        </button>
                      </span>
                    </Banner>
                  ) : (
                    !editing && (
                      <div className="row">
                        <button className="btn sm" onClick={() => void runCheck(k.id, false)} disabled={checking !== null} aria-label={`Проверить «${k.name}»`}>
                          {checking === k.id ? "Проверяем…" : "Проверить"}
                        </button>
                        {canEdit && (
                          <button className="btn sm" onClick={() => openEdit(k.id)} aria-label={`Изменить «${k.name}»`}>
                            Изменить
                          </button>
                        )}
                        {canEdit && (
                          <button className="btn sm danger" onClick={() => setConfirmId(k.id)} aria-label={`Удалить «${k.name}»`}>
                            Удалить
                          </button>
                        )}
                      </div>
                    )
                  )}
                  {canEdit && editing && (
                    <KeyForm key={`${k.id}-${formNonce}`} original={k} models={models[k.id] ?? []} first={false} busy={saving} error={formError} onSubmit={(v) => void save(v, k)} onCancel={closeForm} />
                  )}
                </article>
              </li>
            );
          })}
        </ul>
      )}

      {showCreate ? (
        <section className="card stack" aria-labelledby="k-add-h">
          <div className="panel-title" style={{ marginBottom: 0 }}>
            <h2 id="k-add-h">Добавить ключ</h2>
          </div>
          <KeyForm key={`new-${formNonce}`} original={null} models={[]} first={items.length === 0} busy={saving} error={editId ? null : formError} onSubmit={(v) => void save(v, null)} onCancel={items.length > 0 ? closeForm : undefined} />
        </section>
      ) : (
        canEdit && (
          <div className="row">
            <button className="btn" onClick={openAdd}>
              Добавить ключ
            </button>
          </div>
        )
      )}
    </div>
  );
}
