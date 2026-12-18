import { useState } from "react";
import { useMe, useSession } from "../auth/session";
import { isOwner } from "../roles";
import { toast } from "../ui/kit";

/**
 * Название проекта в «Настройках» (решение 107: переименовывает только владелец проекта, PATCH /api/projects/{id}).
 * Меняется только видимое название; код проекта для поддержки (slug), данные и подключения остаются прежними.
 * Название публично как заголовок блога на поддомене (blog.py, blog_title; docs/CLIENT-BLOG.md).
 * Нужно, например, чтобы у двух проектов с одним сайтом названия различались (решение 949, возможный дубль).
 */
const ERRORS: Record<string, string> = {
  bad_name: "Название: от 1 до 200 знаков, без служебных символов.",
  owner_only: "Название меняет только владелец проекта.",
  project_not_found: "Проект не найден. Обновите страницу.",
};

export function ProjectName() {
  const me = useMe();
  const { renameProject } = useSession();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState(me.client.name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const owner = isOwner(me) && !me.support;

  async function save() {
    const next = name.trim();
    if (next === me.client.name) {
      setOpen(false);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await renameProject(me.client.id, next);
      setOpen(false);
      toast("Название проекта изменено");
    } catch (e) {
      const code = (e as { code?: string }).code ?? "";
      setError(ERRORS[code] ?? "Не удалось сохранить. Попробуйте еще раз.");
    } finally {
      setBusy(false);
    }
  }

  if (!open) {
    return (
      <div>
        <dt className="muted">Проект</dt>
        <dd style={{ margin: 0 }} className="row">
          <span>{me.client.name}</span>
          {owner && (
            <button
              className="btn ghost sm"
              type="button"
              onClick={() => {
                setName(me.client.name);
                setError(null);
                setOpen(true);
              }}
            >
              Переименовать
            </button>
          )}
        </dd>
      </div>
    );
  }
  return (
    <div>
      <dt className="muted">Проект</dt>
      <dd style={{ margin: 0 }}>
        <form
          className="stack"
          aria-label="Переименование проекта"
          onSubmit={(e) => {
            e.preventDefault();
            void save();
          }}
        >
          <label className="stack">
            <span className="small">Название проекта</span>
            <input value={name} maxLength={200} autoComplete="off" onChange={(e) => setName(e.target.value)} />
          </label>
          <p className="xs muted">Меняется только название. Код проекта для поддержки, данные и подключения остаются прежними. Название видно в кабинете и в заголовке блога на нашем поддомене, если он подключен.</p>
          {error && (
            <p className="small" role="alert">
              {error}
            </p>
          )}
          <div className="row">
            <button className="btn primary sm" type="submit" disabled={busy}>
              {busy ? "Сохраняем" : "Сохранить"}
            </button>
            <button className="btn ghost sm" type="button" disabled={busy} onClick={() => setOpen(false)}>
              Отмена
            </button>
          </div>
        </form>
      </dd>
    </div>
  );
}
