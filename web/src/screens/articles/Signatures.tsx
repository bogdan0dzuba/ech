import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import { ApiRequestError, type ChannelSignatures } from "../../api/types";
import { errorText } from "../../errors";
import { Banner, LoadingBlock, toast } from "../../ui/kit";
import { channelLabel } from "./channelLabel";
import { CALL_ERROR, isPage, often } from "./PostCall";

const SAMPLE: Record<string, string> = {
  site: "Остались вопросы? Напишите в бот: t.me/имя_бота",
  dzen: "Больше примеров на нашем сайте: адрес сайта",
  tg: "Вопросы можно задать в боте @имя_бота",
  vk: "Вопросы можно задать в группе: vk.com/имя_группы",
  threads: "Ответим в Telegram: t.me/имя_бота",
};
const NEW = "new";
type Form = { pick: string; name: string; text: string; every: number; loose: boolean };
const TEN = Array.from({ length: 10 }, (_, i) => i + 1);

/** «Подписи и призывы»: подписи под именем у каждой площадки и правило, какой и как часто ставить. Одно правило на площадку.
 * channel и onHere: окно открыли из поста, подпись можно поставить только в него. here: своя подпись этого поста. */
export function SignatureDialog({ channel, here = "", onClose, onSaved, onHere }: {
  channel?: string; here?: string; onClose: () => void; onSaved: () => void; onHere?: (text: string) => Promise<unknown>;
}) {
  const api = useApi();
  const id = useId();
  const box = useRef<HTMLDialogElement>(null);
  const [list, setList] = useState<ChannelSignatures[] | null>(null);
  const [net, setNet] = useState(channel ?? "");
  const [pick, setPick] = useState(NEW);
  const [name, setName] = useState("");
  const [text, setText] = useState("");
  const [every, setEvery] = useState(0);
  const [loose, setLoose] = useState(false); // на экране правило, у которого нет имени
  // набранное и не сохраненное живет до закрытия окна: у каждой площадки свое, начатая новая подпись тоже
  const left = useRef<Record<string, Form>>({});
  const started = useRef<Record<string, Form>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const at = list?.find((c) => c.channel === net);
  const every_ = often(net), page = isPage(net);
  /** Показать подпись сети: выбранную, иначе ту, что ставится сама, иначе первую. */
  function show(all: ChannelSignatures[], to: string, want?: string) {
    const c = all.find((x) => x.channel === to);
    const t = want === NEW ? undefined : c?.templates.find((x) => x.id === (want ?? c.rule?.template)) ?? (want || c?.rule ? undefined : c?.templates[0]);
    // правило есть, а имени у подписи нет: ее написали раньше прямо в посте
    const nameless = !t && want !== NEW && c?.rule && !c.rule.template ? c.rule : null;
    setNet(to);
    setLoose(!!nameless);
    setPick(t?.id ?? NEW);
    setName(t?.name ?? "");
    setText(t?.text ?? nameless?.text ?? "");
    setEvery(t ? (c?.rule?.template === t.id ? c.rule.every : 0) : nameless?.every ?? 0);
    setError(null);
  }
  const put = (f: Form) => { setPick(f.pick); setName(f.name); setText(f.text); setEvery(f.every); setLoose(f.loose); };
  /** Уходим с набранного: запоминаем его, чтобы вернуть. */
  function leave() {
    left.current[net] = { pick, name, text, every, loose };
    if (pick === NEW && !loose) started.current[net] = left.current[net];
  }
  function toNet(to: string) {
    leave();
    show(list!, to);
    const f = left.current[to];
    if (f && (f.pick === NEW || list!.find((c) => c.channel === to)?.templates.some((t) => t.id === f.pick))) put(f);
  }
  function toPick(to: string) {
    leave();
    show(list!, net, to);
    if (to === NEW && started.current[net]) put(started.current[net]);
  }
  useEffect(() => {
    const el = box.current;
    if (el && !el.open) { if (el.showModal) el.showModal(); else el.setAttribute("open", ""); }
    let live = true;
    api.getSignatures().then((all) => {
      if (!live) return;
      setList(all);
      const to = all.some((c) => c.channel === channel) ? channel! : all[0]?.channel ?? "";
      if (!to) return;
      show(all, to);
      if (here) { setPick(NEW); setName(""); setText(here); setEvery(0); setLoose(false); }
    }, (e) => { if (live) setError(errorText(e)); });
    return () => { live = false; };
    // окно открывают заново на каждый пост: список читаем один раз
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function run(job: () => Promise<ChannelSignatures[] | unknown>, done: string, close: boolean) {
    setBusy(true);
    setError(null);
    try {
      const next = await job();
      toast(done);
      onSaved();
      if (close) onClose();
      else if (Array.isArray(next)) { setList(next); show(next, net); }
    } catch (e) {
      const code = e instanceof ApiRequestError ? e.code : null;
      setError((code && CALL_ERROR[code]) || (code === "not_decidable" ? page ? "Эта статья уже выходит, подпись в ней не поменять." : "Этот пост уже уходит, подпись в нем не поменять." : errorText(e)));
    } finally {
      setBusy(false);
    }
  }
  const rule = at?.rule ?? null;
  function save(e: FormEvent) {
    e.preventDefault();
    void run(async () => {
      const next = await api.saveSignature(net, { id: pick === NEW ? null : pick, name, text, every });
      // правило без имени показано здесь же: «только вручную» выключает его, даже если текст поправили
      return loose && !every ? api.stopSignature(net) : next;
    }, "Подпись сохранена", true);
  }
  const ruled = at?.templates.find((t) => t.id === rule?.template);
  const replaces = rule && every > 0 && rule.template !== (pick === NEW ? "" : pick) && (ruled?.text ?? rule.text) !== text.trim();
  return (
    <dialog ref={box} className="sign-dialog" aria-labelledby={`${id}-h`} onClose={onClose} onCancel={(e) => { if (busy) e.preventDefault(); }}>
      <div className="sign-dialog-h">
        <h2 id={`${id}-h`}>Подписи и призывы</h2>
        <button type="button" className="btn ghost sm" aria-label="Закрыть" disabled={busy} onClick={onClose}>✕</button>
      </div>
      {!list && !error && <LoadingBlock rows={3} label="Загружаем подписи" />}
      {list && !at && <p>Подписи ставятся в посты соцсетей. <Link to="/connect">Подключите Telegram или ВКонтакте</Link>, и они появятся здесь.</p>}
      {at && (
        <form className="stack" onSubmit={save}>
          <div className="field">
            <label htmlFor={`${id}-net`}>Площадка</label>
            <select id={`${id}-net`} className="input" value={net} disabled={busy} onChange={(e) => toNet(e.target.value)}>
              {list!.map((c) => <option key={c.channel} value={c.channel}>{channelLabel(c)}{c.on ? "" : isPage(c.channel) ? " (сейчас не ставится)" : " (посты сейчас не выходят)"}</option>)}
            </select>
          </div>
          {rule && (
            <div className="sign-rule">
              <span className="small">Сейчас сама ставится {every_[rule.every]}: {ruled ? `«${ruled.name}»` : `«${rule.text}»`}</span>
              <button type="button" className="btn sm ghost" disabled={busy} onClick={() => void run(() => api.stopSignature(net), "Подпись больше не ставится сама", false)}>Выключить</button>
            </div>
          )}
          <div className="field">
            <label htmlFor={`${id}-pick`}>Сохраненные подписи</label>
            <div className="sign-pick">
              <select id={`${id}-pick`} className="input" value={pick} disabled={busy} onChange={(e) => toPick(e.target.value)}>
                {at.templates.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                {pick === NEW && <option value={NEW}>Новая подпись</option>}
              </select>
              {pick !== NEW && <button type="button" className="btn" disabled={busy} onClick={() => toPick(NEW)}>+ Создать</button>}
              {pick !== NEW && <button type="button" className="btn ghost" disabled={busy} onClick={() => void run(() => api.deleteSignature(net, pick), "Подпись удалена", false)}>Удалить</button>}
            </div>
          </div>
          <div className="field">
            <label htmlFor={`${id}-name`}>Название</label>
            <input id={`${id}-name`} className="input" maxLength={45} value={name} disabled={busy} placeholder="Например: вопросы в бот" onChange={(e) => setName(e.target.value)} />
          </div>
          <div className="field">
            <label htmlFor={`${id}-text`}>Текст подписи</label>
            <textarea id={`${id}-text`} className="input" rows={2} maxLength={200} value={text} disabled={busy} placeholder={SAMPLE[net]} aria-describedby={`${id}-hint`} onChange={(e) => setText(e.target.value)} />
            <span id={`${id}-hint`} className="small muted">До 200 знаков, одна ссылка: бот, группа или ваш сайт. Без цен, скидок и телефонов{net === "tg" || net === "threads" ? " и без рекламы услуг: в этой сети она нарушает закон" : ""}.</span>
          </div>
          <div className="field">
            <label htmlFor={`${id}-every`}>Добавлять автоматически</label>
            <select id={`${id}-every`} className="input" value={every} disabled={busy} onChange={(e) => setEvery(Number(e.target.value))}>
              <option value={0}>Нет, только вручную</option>
              {Object.entries(every_).map(([n, words]) => <option key={n} value={n}>{words[0].toUpperCase() + words.slice(1)}</option>)}
            </select>
          </div>
          <div className="sign-plan">
            <b className="small">{every ? `Подпись в ${Math.floor(10 / every)} из 10 ${page ? "статей" : "постов"}` : "Сама ставиться не будет"}</b>
            <ol aria-hidden="true">{TEN.map((n) => <li key={n} data-on={every > 0 && n % every === 0}>{n}</li>)}</ol>
            {replaces && <span className="small">Заменит правило «{ruled?.name ?? rule.text}»: на площадке оно одно.</span>}
            <span className="small muted">Своя подпись {page ? "статьи" : "поста"} и «Пропустить здесь» важнее правила.</span>
          </div>
          {error && <Banner kind="crit">{error}</Banner>}
          <div className="row">
            <button className="btn primary" disabled={busy || !name.trim() || !text.trim()}>Сохранить</button>
            {onHere && net === channel && <button type="button" className="btn" disabled={busy || !text.trim()} onClick={() => void run(() => onHere(text), page ? "Подпись стоит только в этой статье" : "Подпись стоит только в этом посте", true)}>Только здесь</button>}
          </div>
        </form>
      )}
      {!at && error && <Banner kind="crit">{error}</Banner>}
    </dialog>
  );
}
