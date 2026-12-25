import { useState } from "react";
import { useApi } from "../../api/context";
import { emitProjectChanged } from "../../api/events";
import type { AdminClient, TestTag } from "../../api/types";
import { aiKeyErrorText } from "../aiKeysModel";
import { TEST_TAGS } from "../../ui/SiteTags";

/** Метка и архив проекта: вызов сервера и слова отказа одни в строке списка, карточке и сообщении «Вернуть». */
export function useClientMarks(onChanged: (archived?: boolean) => void) {
  const api = useApi();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function run(act: () => Promise<void>, archived?: boolean) {
    setBusy(true);
    setError(null);
    try {
      await act();
      emitProjectChanged(); // метки и состав переключателя сайтов берутся из данных входа
      onChanged(archived);
    } catch (e) {
      setError((e as { code?: string }).code === "client_pays"
        ? "У клиента действует платный тариф, из списка его не убрать. Если это не клиент, сначала поставьте метку."
        : (e as { code?: string }).code === "client_deleted" ? "Данные этого клиента удалены, метка и архив для него не нужны." : aiKeyErrorText(e));
    } finally {
      setBusy(false);
    }
  }
  return {
    busy, error,
    mark: (id: string, value: string) => run(() => api.setClientTest(id, value !== "", value === "training" || value === "not_client" ? value : null)),
    archive: (id: string, archived: boolean) => run(() => api.setClientArchived(id, archived), archived),
  };
}

/** Метка «Тест», «Тренировка», «Не клиент» и архив. Работу сайта не меняют, ничего не удаляют, клиенту не видны. */
export function ClientMarks({ c, name, onChanged }: { c: AdminClient; name: string; onChanged: (archived?: boolean) => void }) {
  const marks = useClientMarks(onChanged);
  const value: "" | "test" | TestTag = c.test ? c.test_tag ?? "test" : "";
  return (
    <div className="cl-marks" role="group" aria-label={`Метка и архив ${name}`}>
      <label className="cl-sort">
        <span className="small muted">Метка</span>
        <select className="input" value={value} disabled={marks.busy} onChange={(e) => void marks.mark(c.id, e.target.value)}>
          <option value="">Без метки, это клиент</option>
          {(Object.keys(TEST_TAGS) as (keyof typeof TEST_TAGS)[]).map((k) => <option key={k} value={k}>{TEST_TAGS[k]}</option>)}
        </select>
      </label>
      <button type="button" className="btn sm" disabled={marks.busy} onClick={() => void marks.archive(c.id, !c.archived)}>{c.archived ? "Вернуть из архива" : "Убрать в архив"}</button>
      <p className="small muted">Сайт с меткой стоит в конце списка, сайт из архива виден только в отборе «Архив». Сам сайт работает как прежде, ничего не удаляется.</p>
      {marks.error && <p className="err" role="alert">{marks.error}</p>}
    </div>
  );
}
