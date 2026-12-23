import { useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import { WP_SECTIONS_MAX, type WordPressAccess } from "../api/types";
import { useMe } from "../auth/session";
import { wordpressErrorText } from "../errors";
import { isConnectionChanged } from "../expectedSite";
import { isOwner } from "../roles";
import { Banner } from "../ui/kit";

const DEFAULT = "Рубрика по умолчанию на сайте";

/**
 * Раздел (рубрика) WordPress, в который выходят статьи. Сервер ищет его сам при подключении, здесь видно, что он нашел,
 * и раздел можно сменить. Список прочитан на последней проверке доступа: обновляет его «Проверить подключение».
 * Состояние не прочитали или сервер прежней версии: блока нет, о самом доступе рассказывает его карточка.
 */
export function WordPressSection() {
  const api = useApi();
  const owner = isOwner(useMe());
  const [data, setData] = useState<WordPressAccess | null>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    api.getWordPressAccess().then((d) => alive.current && setData(d), () => undefined);
    return () => {
      alive.current = false;
    };
  }, [api]);

  if (!data?.section || (data.status !== "connected" && data.status !== "action_required")) return null;
  const { section, sections } = data;
  const chosen = section.id === null ? "" : String(section.id);
  const value = draft ?? chosen;
  const list = sections ?? [];
  const listed = section.id === null || list.some((s) => s.id === section.id);
  const gone = !listed && sections != null && list.length < WP_SECTIONS_MAX;
  const missed = section.source === "auto" && section.id === null;
  const unread = missed && !sections;
  const name = section.id === null ? DEFAULT : (section.name ?? "без названия");

  async function save(id: number | null) {
    setBusy(true);
    setError(null);
    try {
      const next = await api.setWordPressSection(id, data?.version);
      if (!alive.current) return;
      setData(next);
      setDraft(null);
    } catch (err) {
      if (!alive.current) return;
      setError(isConnectionChanged(err) ? "Доступ к WordPress с тех пор заменили. Обновите страницу и выберите раздел снова." : wordpressErrorText(err));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  if (!owner) return <p className="small" style={{ margin: 0 }}><span className="muted">Раздел для статей: </span>{name}</p>;
  return (
    <div className="stack" data-wp-section>
      {gone && <Banner kind="warn">Раздела «{name}» на сайте больше нет, статьи в него не выйдут. Выберите другой.</Banner>}
      {missed && !unread && <Banner kind="warn">Мы не нашли на сайте раздел статей. Выберите его, иначе статьи выйдут в рубрику по умолчанию.</Banner>}
      {unread && <Banner kind="warn">Не удалось прочитать разделы сайта: возможно, их закрыл плагин защиты. Статьи выйдут в рубрику по умолчанию.</Banner>}
      <div className="field">
        <label htmlFor="wp-section">Раздел для статей</label>
        <select id="wp-section" className="input" value={value} disabled={busy || !sections} onChange={(e) => setDraft(e.target.value)}>
          <option value="">{DEFAULT}</option>
          {!listed && <option value={chosen}>{name}</option>}
          {list.map((s) => <option key={s.id} value={String(s.id)}>{`${s.name} (${s.count})`}</option>)}
        </select>
        <p className="hint">
          {sections
            ? `${section.source === "auto" && section.id !== null && !gone ? "Раздел нашли сами, его можно сменить. " : ""}В скобках число записей. Уже вышедшие статьи не переносим.`
            : `Чтобы увидеть разделы сайта, нажмите «Проверить подключение». Если список ${unread ? "снова " : ""}не появится, его закрывает плагин защиты сайта.`}
        </p>
      </div>
      {error && <p className="error-text" role="alert" style={{ margin: 0 }}>{error}</p>}
      {value !== chosen && (
        <div className="row">
          <button type="button" className="btn primary" disabled={busy} onClick={() => void save(value === "" ? null : Number(value))}>{busy ? "Сохраняем…" : "Сохранить раздел"}</button>
          <button type="button" className="btn ghost" disabled={busy} onClick={() => { setDraft(null); setError(null); }}>Отмена</button>
        </div>
      )}
      {missed && value === chosen && (
        <div className="row">
          <button type="button" className="btn ghost" disabled={busy} onClick={() => void save(null)}>{busy ? "Сохраняем…" : "Оставить рубрику по умолчанию"}</button>
        </div>
      )}
    </div>
  );
}
