import { useId, useState } from "react";
import { useApi } from "../../api/context";
import { emitProjectChanged } from "../../api/events";
import { ApiRequestError, type HandoffPerson, type ProjectHandoff as State } from "../../api/types";
import { Banner, useAsync } from "../../ui/kit";
import { TotpReauth } from "../Totp";

/** start: форму уже попросили кнопкой в строке списка, показываем ее сразу. */
type Props = { id: string; url: string; onChanged: () => void; start?: boolean };
const SERVICE = { yandex: "Яндекс", google: "Google" } as const;
const PROBLEM: Record<string, string> = {
  project_limit: "достигнут предел проектов",
  project_exists: "такой сайт уже есть",
  staff_unavailable: "недоступен",
};

const person = (p: HandoffPerson) => (p.login && p.login !== p.name ? `${p.name} (${p.login})` : p.name);

/** Что стирает отключение сервиса (connections.revoke). */
const ERASED = {
  yandex: "При отключении Яндекса сотрутся популярные запросы Вебмастера, их следы в стратегии и отчетах и чтение статей: чтение соберется заново не дальше 12 недель назад, следы в прежних версиях стратегии не вернутся.",
  google: "При отключении Google его числа сотрутся и соберутся заново.",
} as const;
const erased = (personal: State["personal"]) => personal.map((p) => ERASED[p]).join(" ");

/** Почему передать нельзя и что сделать. Те же коды сервер возвращает и в ответ на передачу. */
export function handoffProblem(code: string, personal: State["personal"] = []): string {
  switch (code) {
    case "personal_connection": {
      const names = personal.map((p) => SERVICE[p]).join(" и ") || "Аналитика";
      return `${names}: подключено личным аккаунтом сотрудника, такой доступ другому не передаем. Пусть сотрудник отключит сервис в «Настройках» проекта и отправит клиенту ссылку «Запросить доступы». Когда клиент подтвердит, проект можно передать. ${erased(personal)} Если человек уже ушел, отключите его в «Команде»: тогда сервис отключит сама передача.`;
    }
    case "last_project": return "Это единственный проект сотрудника, без проекта его кабинет не откроется. Сначала заведите ему другой проект. Если человек уходит, отключите его в «Команде»: тогда передать можно и последний.";
    case "team_project": return "Это общий сайт команды. Сначала уберите назначение: «Клиенты», «Настроить общий сайт команды».";
    case "domain_move_pending": return "Подготовлен переход на другой домен. Сначала завершите или отмените его.";
    case "project_unavailable": return "Проект сейчас нельзя передать: он внутренний, удаляется или у него нет сайта.";
    case "owner_unavailable": return "Проект принадлежит самому клиенту, а не сотруднику.";
    case "project_limit": return "У выбранного сотрудника достигнут предел проектов.";
    case "project_exists": return "У выбранного сотрудника уже есть проект с этим сайтом.";
    case "staff_unavailable": return "Выбранный человек больше не сотрудник или отключен.";
    case "owner_changed": return "Владелец проекта уже изменился.";
    case "site_changed": return "Адрес сайта изменился. Откройте карточку заново.";
    default: return "Не удалось подтвердить результат. Обновите данные перед повтором.";
  }
}

export default function ProjectHandoff({ id, url, onChanged, start }: Props) {
  const api = useApi();
  const q = useAsync(() => api.getProjectHandoff(id), [api, id]);
  if (q.status === "loading") return start ? <p className="small muted" role="status">Загружаем сотрудников…</p> : null;
  if (q.status === "error") {
    if (q.error instanceof ApiRequestError && [401, 403, 404].includes(q.error.status)) return start ? <p role="status">Передать этот проект сейчас нельзя.</p> : null;
    return <button type="button" className="btn sm" onClick={q.retry}>Повторить проверку передачи проекта</button>;
  }
  // кабинет самого клиента: передавать его сотруднику нельзя, поэтому и действия нет
  if (!q.data?.owner) return start ? <p role="status">Передать этот проект сейчас нельзя.</p> : null;
  return <Controls id={id} url={url} state={q.data} owner={q.data.owner} start={start} reload={() => { q.retry(); onChanged(); }} />;
}

function Controls({ id, url, state, owner, start = false, reload }: { start?: boolean; id: string; url: string; state: State; owner: HandoffPerson; reload: () => void }) {
  const api = useApi();
  const panel = useId();
  const [open, setOpen] = useState(start);
  const [to, setTo] = useState("");
  const [ask, setAsk] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const target = state.staff.find((p) => p.id === to);
  const personal = state.reason ? [] : state.personal; // сервисы ушедшего сотрудника: их отключит сама передача

  async function submit() {
    if (busy || !target) return;
    setBusy(true);
    setError("");
    try {
      await api.handoffProject(id, { expected_url: url, from_user_id: owner.id, to_user_id: target.id, disconnect: personal });
      emitProjectChanged(); // кто ведет сайт, экраны берут из данных входа
      reload();
    } catch (e) {
      const code = e instanceof ApiRequestError ? e.code : "network";
      setError(code);
      if (code !== "reauth_required") setAsk(false);
      setBusy(false);
    }
  }

  return (
    <section className="stack" aria-label="Передача проекта" style={{ minWidth: 0, overflowWrap: "anywhere" }}>
      <div className="cl-action">
        <div>
          <b>Проект ведет {person(owner)}</b>
          <p className="small muted">Передайте проект другому сотруднику: сайт, статьи, тариф и доступы клиента по ссылке останутся{state.personal.length ? "" : ", числа тоже"}.</p>
        </div>
        <button type="button" className="btn sm" aria-expanded={open} aria-controls={panel} disabled={busy}
          onClick={() => { setOpen(!open); setAsk(false); setError(""); }}>{open ? "Свернуть" : "Передать другому сотруднику"}</button>
      </div>
      <div id={panel} hidden={!open}>
        {open && <div className="stack">
          {state.reason ? <Banner kind="warn">{handoffProblem(state.reason, state.personal)}</Banner>
            : state.staff.length === 0 ? <p>Других сотрудников нет. Добавьте человека в «Команде».</p>
            : !ask ? <>
              <label className="field">Кому передать
                <select className="input" value={to} onChange={(e) => { setTo(e.target.value); setError(""); }}>
                  <option value="">Выберите сотрудника</option>
                  {state.staff.map((p) => <option key={p.id} value={p.id} disabled={p.problem !== null}>
                    {person(p)}{p.problem ? `: ${PROBLEM[p.problem] ?? "недоступен"}` : ""}</option>)}
                </select>
              </label>
              <button type="button" className="btn admin" disabled={!target || target.problem !== null} onClick={() => { setError(""); setAsk(true); }}>Проверить и передать</button>
            </> : target && <>
              <p>Передать {url} от <b>{person(owner)}</b> к <b>{person(target)}</b>?</p>
              <ul className="small">
                <li>{owner.name}: управление проектом сразу пропадет из «Моих сайтов». Если сотруднику открыт раздел «Клиенты», останется просмотр.</li>
                {personal.length > 0 && <li>{personal.map((p) => SERVICE[p]).join(" и ")}: личное подключение прежнего сотрудника отключится, доступ у клиента запросит новый. {erased(personal)}</li>}
                <li>Неотвеченная ссылка «Запросить доступы» перестанет действовать, новую отправит новый сотрудник.</li>
                <li>Настройка сайта под ключ, даже законченная, остановится: сделанное останется, новый сотрудник запустит ее своей кнопкой.</li>
                <li>Личный чат Telegram, привязанный по коду прежнего сотрудника, отвяжется, группы и каналы останутся.</li>
              </ul>
              {error === "reauth_required" ? <TotpReauth onDone={() => setError("")} />
                : <button type="button" className="btn admin" disabled={busy} onClick={() => void submit()}>{busy ? "Передаем…" : "Передать проект"}</button>}
              <button type="button" className="btn ghost" disabled={busy} onClick={() => { setAsk(false); setError(""); }}>Вернуться</button>
            </>}
          {error && error !== "reauth_required" && <>
            <Banner kind="crit">{handoffProblem(error, state.personal)}</Banner>
            <button type="button" className="btn" onClick={reload}>Обновить данные</button>
          </>}
        </div>}
      </div>
    </section>
  );
}
