import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { AiProbeClient, AiProbeState, AiProbeSystem } from "../api/types";
import { useAlive } from "../ui/useAlive";
import { Badge, Banner, ErrorState, LoadingBlock, PageHead, plural, toast } from "../ui/kit";
import { Segmented } from "../ui/Segmented";
import { AiPanelEditor } from "./AiPanelEditor";
import { REAUTH_TEXT, isReauth } from "./aiKeysModel";
import { afterLaunch, blocker, clientState, firstPick, price, probeErrorText, rubUp, sameAsNow, waiting } from "./aiProbeModel";
import { TotpReauth } from "./Totp";
import "../screens/Settings.css";
import "./AiProbe.css";

const HOST = (url: string) => url.replace(/^https?:\/\//, "").replace(/\/$/, "");

/** «Замер нейросетей» (Issue #662, B14.14): выбор, цена, вопросы клиентов, включение и остановка. Только суперадмин. */
export default function AiProbe() {
  const api = useApi();
  const alive = useAlive();
  const [state, setState] = useState<AiProbeState | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [picked, setPicked] = useState<string[]>([]);
  const [perMonth, setPerMonth] = useState<1 | 2>(1);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reauth, setReauth] = useState(false);

  /** choice: взять с сервера и выбор; иначе выбор на экране остается, меняются только данные. */
  const load = useCallback(async (choice: boolean) => {
    try {
      const s = await api.getAiProbe();
      if (!alive.current) return;
      setLoadError(null);
      setState(s);
      if (choice) {
        setPicked(firstPick(s));
        setPerMonth(s.per_month);
      }
    } catch (e) {
      if (alive.current) setLoadError(probeErrorText(e));
    }
  }, [api, alive]);
  useEffect(() => { void load(true); }, [load]);

  async function act(work: () => Promise<AiProbeState>, done: string) {
    setBusy(true);
    setError(null);
    try {
      const next = await work();
      if (!alive.current) return;
      setState(next);
      toast(done);
    } catch (e) {
      if (!alive.current) return;
      if (isReauth(e)) setReauth(true);
      setError(probeErrorText(e));
      await load(false); // сумма или ключ могли измениться: показываем нынешние
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  if (!state) return loadError ? <ErrorState title="Не удалось загрузить замер" hint={loadError} onRetry={() => void load(true)} /> : <LoadingBlock rows={4} label="Загружаем замер" />;
  const cost = price(state, picked, perMonth);
  const why = blocker(state, picked, perMonth);
  const running = state.launched && state.server_on;
  const stuck = waiting(state);
  return (
    <div className="set">
      <PageHead title="Замер нейросетей" sub="Спрашиваем нейросети о нише клиента и смотрим, называют ли они его." />
      {loadError && <Banner kind="warn">Данные могли устареть: {loadError}</Banner>}
      <section className="card stack" aria-labelledby="probe-now">
        <div className="panel-title" style={{ marginBottom: 0 }}>
          <h2 id="probe-now">Сейчас</h2>
          <Badge tone={running && !stuck.length ? "ok" : state.launched ? "warn" : undefined}>{running ? stuck.length ? "Ждет ключ" : "Замер идет" : state.launched ? "Остановлен на сервере" : "Выключен"}</Badge>
        </div>
        <p className="small muted">
          {state.launched || state.spent_kop > 0 ? `В этом месяце потрачено ${rubUp(state.spent_kop)}${state.launched ? ` из ${rubUp(state.limit_kop)}` : ""}.` : "Платных вопросов нет, деньги не тратятся."}
        </p>
        {stuck.length > 0 && <Banner kind="warn">Не спрашиваем: {stuck.join(", ")}. Нужен рабочий ключ.</Banner>}
        {state.budget_short && <Banner kind="warn">Прежней суммы на всех не хватит: клиентов или цена стали больше. Проверьте новую сумму ниже и подтвердите ее.</Banner>}
        {state.launched && <div className="row"><button type="button" className="btn danger sm" disabled={busy} onClick={() => void act(() => api.stopAiProbe(), "Замер остановлен")}>Остановить замер</button></div>}
      </section>

      <section className="card stack" aria-labelledby="probe-what">
        <h2 id="probe-what">Кого и как часто спрашивать</h2>
        <ul className="probe-systems">
          {state.systems.map((s) => (
            <SystemRow key={s.system} s={s} on={picked.includes(s.system)} busy={busy}
              onPick={(on) => setPicked(on ? [...picked, s.system] : picked.filter((x) => x !== s.system))} />
          ))}
        </ul>
        <div className="row"><Segmented label="Как часто" value={String(perMonth) as "1" | "2"} options={[{ id: "1", label: "Раз в месяц" }, { id: "2", label: "Два раза в месяц" }]}
          onChange={(v) => setPerMonth(v === "2" ? 2 : 1)} /></div>
        <p>
          На клиента до <b>{rubUp(cost.client)}</b> в месяц, на {plural(state.clients, "клиента", "клиентов", "клиентов")} с утвержденными вопросами до <b>{rubUp(cost.month)}</b>.
        </p>
        {reauth && <TotpReauth text={REAUTH_TEXT} onDone={() => { setReauth(false); setError(null); }} />}
        {error && <Banner kind="crit">{error}</Banner>}
        {sameAsNow(state, picked, perMonth) ? <p className="small muted">{running && !stuck.length ? "Так и работает сейчас." : "Этот выбор уже подтвержден."}</p> : (
          <div className="stack">
            <div className="row">
              <button type="button" className="btn admin" disabled={busy || why !== null} aria-describedby={why ? "probe-why" : undefined}
                onClick={() => void act(() => api.launchAiProbe({ systems: picked, per_month: perMonth, month_kop: cost.month }), "Замер включен")}>
                {state.launched ? "Изменить замер" : "Включить замер"}: до {rubUp(cost.month)} в месяц
              </button>
            </div>
            <p className="small muted" id="probe-why">{why ?? afterLaunch(state)}</p>
          </div>
        )}
      </section>

      <section className="set-group set-long" aria-label="Вопросы клиентов">
        <h2 className="set-title">Вопросы клиентов</h2>
        <div className="set-list">
          {state.client_list.length === 0 && <p className="set-body small muted">Клиентов с сайтом пока нет.</p>}
          {state.client_list.map((c) => <ClientRow key={c.id} c={c} onChanged={() => void load(false)} />)}
        </div>
      </section>
    </div>
  );
}

function SystemRow({ s, on, busy, onPick }: { s: AiProbeSystem; on: boolean; busy: boolean; onPick: (on: boolean) => void }) {
  return (
    <li>
      <label className="check-row">
        <input type="checkbox" checked={on} disabled={busy} onChange={(e) => onPick(e.target.checked)} />
        <span>
          <b>{s.title}</b>, до {rubUp(s.client_kop)} за замер одного клиента
          {s.kind === "model" && <span className="small muted"> · отвечает без поиска, только то, что знает сама</span>}
        </span>
      </label>
      {s.key === "ok" ? <Badge tone="ok">Ключ есть</Badge> : <Badge tone={s.key === "failed" ? "crit" : "warn"}>{s.key === "failed" ? "Ключ не подошел" : "Нужен ключ"}</Badge>}
      {s.key !== "ok" && (
        <p className="small muted probe-key">
          {s.key === "failed" ? "Замените ключ" : "Добавьте ключ"} в <Link to="/admin/ai-keys">«Ключах ИИ»</Link>: адрес API <span className="mono">{s.key_url}</span>, в поле «Модель» <span className="mono">{s.key_model}</span>
        </p>
      )}
    </li>
  );
}

function ClientRow({ c, onChanged }: { c: AiProbeClient; onChanged: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <details className="set-row" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="set-head">
        <span className="set-name">{c.name}{c.site && <span className="small muted"> {HOST(c.site)}</span>}</span>
        <span className="set-value">{clientState(c)}</span>
      </summary>
      {open && <div className="set-body"><AiPanelEditor clientId={c.id} onChanged={onChanged} /></div>}
    </details>
  );
}
