import { useState } from "react";
import { useApi } from "../api/context";
import { useMe, useSession } from "../auth/session";
import { errorText } from "../errors";
import { choosesStart, chosenStart, staffStartPath, startPages } from "../startPage";
import { toast } from "../ui/kit";
import { Row } from "./SettingRows";

/** Что открывать сотруднику при входе (Issue #1671). Выбор хранится у человека на сервере и действует на всех его устройствах. */
export function StartPageRow() {
  const me = useMe();
  const api = useApi();
  const { refreshQuiet } = useSession();
  const [busy, setBusy] = useState(false);
  // стрелка на закрытом списке меняет пункт сразу: сохраняем кнопкой, а не каждый пройденный пункт
  const [picked, setPicked] = useState<string | null>(null);
  const pages = startPages(me);
  if (!choosesStart(me)) return null;
  const chosen = chosenStart(me);
  const shown = picked ?? chosen?.key ?? "";
  const byRights = pages.find((p) => p.to === staffStartPath(me))?.label ?? "обзор сайта";
  const save = async () => {
    setBusy(true);
    try {
      await api.setStartPage(shown || null);
      toast(await refreshQuiet() ? "Стартовая страница сохранена" : "Сохранено. Обновите страницу, чтобы увидеть выбор");
      setPicked(null);
    } catch (e) {
      toast(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  return <Row id="start-page" title="Стартовая страница" value={chosen?.label ?? `Обычная: ${byRights}`}>
    <label className="field">При входе открывать
      <select className="input" value={shown} disabled={busy} onChange={(e) => setPicked(e.target.value)}>
        <option value="">Обычная: {byRights}</option>
        {pages.map((p) => <option key={p.key} value={p.key}>{p.label}</option>)}
      </select>
    </label>
    <button type="button" className="btn" disabled={busy || shown === (chosen?.key ?? "")} onClick={() => void save()}>{busy ? "Сохраняем…" : "Сохранить"}</button>
  </Row>;
}
