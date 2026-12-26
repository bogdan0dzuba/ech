import { useState } from "react";
import { useApi } from "../../api/context";
import { emitProjectChanged } from "../../api/events";
import type { AdminClient, TestTag } from "../../api/types";
import { aiKeyErrorText } from "../aiKeysModel";
import { TEST_TAGS } from "../../ui/SiteTags";

const REFUSED: Record<string, string> = {
  client_pays: "У клиента действует платный тариф: не убрать в архив и не скрыть. Если это не клиент, сначала поставьте метку.",
  client_shared: "В этом сайте работает команда, скрыть его нельзя.",
  domain_move_pending: "Идет переход на другой домен. Сначала завершите или отмените его, затем меняйте отметку.",
  client_deleted: "Данные этого клиента удалены, менять здесь нечего.",
};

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
      const code = (e as { code?: string }).code ?? "";
      setError(Object.prototype.hasOwnProperty.call(REFUSED, code) ? REFUSED[code] : aiKeyErrorText(e));
    } finally {
      setBusy(false);
    }
  }
  return {
    busy, error,
    mark: (id: string, value: string) => run(() => api.setClientTest(id, value !== "", value === "training" || value === "not_client" ? value : null)),
    archive: (id: string, archived: boolean) => run(() => api.setClientArchived(id, archived), archived),
    hide: (id: string, hidden: boolean) => run(() => api.setClientHidden(id, hidden)),
  };
}

/** Метка «Тест», «Тренировка», «Не клиент», архив и, у суперадмина, «Скрыть» (canHide; снять можно всегда). Работу сайта не меняют, ничего не удаляют, клиенту не видны. */
export function ClientMarks({ c, name, canHide, onChanged }: { c: AdminClient; name: string; canHide: boolean; onChanged: (archived?: boolean) => void }) {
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
      {canHide && <label className="cl-check">
        <input type="checkbox" checked={c.hidden === true} disabled={marks.busy} onChange={(e) => void marks.hide(c.id, e.target.checked)} />
        <span>Скрыть от остальных администраторов</span>
      </label>}
      <p className="small muted">Сайт с меткой стоит в конце списка, сайт из архива виден только в отборе «Архив». {canHide && "Скрытый сайт видите только вы и те, кто в нем состоит. "}Сам сайт работает как прежде, ничего не удаляется.</p>
      {marks.error && <p className="err" role="alert">{marks.error}</p>}
    </div>
  );
}
