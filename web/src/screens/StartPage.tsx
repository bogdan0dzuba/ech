import { useState } from "react";
import { useApi } from "../api/context";
import { useMe, useSession } from "../auth/session";
import { errorText } from "../errors";
import { chosenStart, staffStartPath, startPages } from "../startPage";
import { toast } from "../ui/kit";
import { Row } from "./SettingRows";

/** Что открывать сотруднику при входе (Issue #1671). Выбор хранится у человека на сервере и действует на всех его устройствах. */
export function StartPageRow() {
  const me = useMe();
  const api = useApi();
  const { refreshQuiet } = useSession();
  const [busy, setBusy] = useState(false);
  const pages = startPages(me);
  if (pages.length < 2) return null;
  const chosen = chosenStart(me);
  const byRights = pages.find((p) => p.to === staffStartPath(me))?.label ?? "обзор сайта";
  const save = async (key: string) => {
    setBusy(true);
    try {
      await api.setStartPage(key || null);
      toast(await refreshQuiet() ? "Стартовая страница сохранена" : "Сохранено. Обновите страницу, чтобы увидеть выбор");
    } catch (e) {
      toast(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  return <Row id="start-page" title="Стартовая страница" value={chosen?.label ?? `Обычная: ${byRights}`}>
    <label className="field">При входе открывать
      <select className="input" value={chosen?.key ?? ""} disabled={busy} onChange={(e) => void save(e.target.value)}>
        <option value="">Обычная: {byRights}</option>
        {pages.map((p) => <option key={p.key} value={p.key}>{p.label}</option>)}
      </select>
    </label>
  </Row>;
}
