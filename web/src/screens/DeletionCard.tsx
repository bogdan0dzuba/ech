import { useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { DeletionState, DeletionStatus } from "../api/types";
import { useMe, useSession } from "../auth/session";
import { isOwner } from "../roles";
import { Badge, Banner, fmtDate, toast } from "../ui/kit";
import { canRequestAgain, CONFIRM_WORD, DELETION_STATUS, deletionErrorText, isConfirmWord, isReauthError } from "./deletion";

/** Заявка на удаление аккаунта и данных (Issue #195, 152-ФЗ). Подача ничего не удаляет: заявку рассматривает владелец Echo AI. */
export function DeletionCard({ onStatus }: { onStatus?: (pending: DeletionStatus | "error" | null) => void } = {}) {
  const api = useApi();
  const { logout } = useSession();
  const owner = isOwner(useMe());
  const [state, setState] = useState<DeletionState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reauth, setReauth] = useState(false);
  const [asking, setAsking] = useState(false);
  const [word, setWord] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let alive = true;
    api.getDeletionRequest().then(
      (s) => alive && setState(s),
      (e) => alive && setError(deletionErrorText(e)),
    );
    return () => {
      alive = false;
    };
  }, [api]);

  // строка «Настроек» свернута: незакрытую заявку называет и ее заголовок
  const pending = state?.request?.status === "new" || state?.request?.status === "approved" ? state.request.status : !state && error ? "error" : null;
  useEffect(() => onStatus?.(pending), [onStatus, pending]);

  async function act(run: () => Promise<DeletionState>, done: string) {
    setBusy(true);
    setError(null);
    setReauth(false);
    try {
      setState(await run());
      setAsking(false);
      setWord("");
      toast(done);
    } catch (e) {
      setError(deletionErrorText(e));
      setReauth(isReauthError(e));
    } finally {
      setBusy(false);
    }
  }

  const req = state?.request ?? null;
  const days = state?.response_working_days || 10;
  return (
    <section className="card stack" aria-labelledby="del-h">
      <div className="panel-title">
        <h2 id="del-h">Удаление данных</h2>
        {req && <Badge tone={DELETION_STATUS[req.status].tone}>{DELETION_STATUS[req.status].label}</Badge>}
      </div>
      <p className="small muted">
        Можно попросить удалить аккаунт и все данные проекта: сайт, бриф, статьи, подключения. Заявку рассматривает владелец Echo AI, ответим не позже чем через {days} рабочих дней. Пока заявка не рассмотрена и не одобрена, ничего не удаляется, и ее можно отозвать. Удаление необратимо.
      </p>
      <p className="small muted">
        Резервные копии хранятся {state?.backup_retention_days ? `до ${state.backup_retention_days} дней` : "ограниченный срок (нет данных)"} и удаляются по сроку хранения. Платежные записи, которые мы обязаны хранить по закону, удалить нельзя: в ответе сообщим, что останется. Три года храним акт об удалении: в нем вместо имен и почт отпечатки адресов (адрес по ним можно сверить, но не прочитать), а еще даты согласий и число удаленных записей.
      </p>
      {error && <Banner kind="crit">{error}</Banner>}
      {reauth && (
        <div className="row">
          <button className="btn sm" onClick={() => void logout()}>
            Выйти и войти заново
          </button>
        </div>
      )}
      {req?.status === "new" && (
        <Banner kind="info">
          Заявка подана {fmtDate(req.created_at)}. Ответим до {fmtDate(req.due_on)}. Данные пока на месте.
        </Banner>
      )}
      {req?.status === "approved" && (
        <Banner kind="warn">
          Заявка одобрена {fmtDate(req.decided_at)}.{req.note ? ` Комментарий: ${req.note}.` : ""} Удаление выполняется отдельным шагом после подтверждения владельца Echo AI: до него данные остаются, статус выполнения появится здесь.
        </Banner>
      )}
      {req?.status === "declined" && (
        <Banner kind="info">
          Заявка отклонена {fmtDate(req.decided_at)}. Причина: {req.note ?? "не указана"}. Можно подать новую.
        </Banner>
      )}
      {req?.status === "withdrawn" && <Banner kind="info">Заявка отозвана. Данные не менялись.</Banner>}
      {req?.status === "done" && <Banner kind="info">Заявка исполнена.</Banner>}
      {!state && !error && <p className="small muted">Загружаем состояние заявки…</p>}
      {state && !owner && <Banner kind="info">Заявку на удаление подает и отзывает только владелец клиента. Попросите его или напишите нам.</Banner>}
      {state && owner && req?.can_withdraw && (
        <div className="row">
          <button className="btn" disabled={busy} onClick={() => void act(() => api.withdrawDeletion(), "Заявка отозвана")}>
            {busy ? "Отзываем…" : "Отозвать заявку"}
          </button>
        </div>
      )}
      {state && owner && canRequestAgain(req?.status ?? null) && !asking && (
        <div className="row">
          <button className="btn danger" onClick={() => { setAsking(true); setError(null); setReauth(false); }}>
            Запросить удаление данных
          </button>
        </div>
      )}
      {state && owner && asking && (
        <Banner kind="warn">
          <b>Подать заявку на удаление аккаунта и данных?</b> Сами данные сейчас не удаляются. Для подтверждения введите слово «{CONFIRM_WORD}».
          <span className="stack" style={{ marginTop: 10 }}>
            <label className="xs" htmlFor="del-word">Слово подтверждения</label>
            <input id="del-word" value={word} maxLength={32} autoComplete="off" onChange={(e) => setWord(e.target.value)} />
            <span className="row">
              <button className="btn danger sm" disabled={busy || !isConfirmWord(word)} onClick={() => void act(() => api.requestDeletion(word), "Заявка подана")}>
                {busy ? "Отправляем…" : "Подать заявку"}
              </button>
              <button className="btn ghost sm" disabled={busy} onClick={() => { setAsking(false); setWord(""); }}>
                Отмена
              </button>
            </span>
          </span>
        </Banner>
      )}
    </section>
  );
}
