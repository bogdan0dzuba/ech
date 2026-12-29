import { useCallback, useEffect, useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type DraftRewriteState } from "../api/types";
import { Badge, Banner, ErrorState, LoadingBlock, toast } from "../ui/kit";
import { useAlive } from "../ui/useAlive";
import { isReauth, notifyBotErrorText, REAUTH_TEXT } from "./notifyBotModel";
import { TotpReauth } from "./Totp";

const rub = (kop: number) => `${Math.ceil(kop / 100).toLocaleString("ru-RU")} руб.`;

/** Платная переделка черновиков клиентами: включена ли, сколько потрачено в этом месяце, выключатель. Только суперадмин. */
export default function DraftRewrite() {
  const api = useApi();
  const alive = useAlive();
  const [state, setState] = useState<DraftRewriteState | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reauth, setReauth] = useState(false);

  const load = useCallback(() => {
    setLoadError(null);
    api.getDraftRewrite().then((s) => alive.current && setState(s), (e) => alive.current && setLoadError(notifyBotErrorText(e)));
  }, [api, alive]);
  useEffect(load, [load]);

  async function toggle(enabled: boolean, pictures = false) {
    setBusy(true);
    setError(null);
    try {
      const next = await (pictures ? api.setDraftPictures(enabled) : api.setDraftRewrite(enabled));
      if (!alive.current) return;
      setState(next);
      toast(pictures ? (enabled ? "Картинки включены" : "Картинки выключены") : enabled ? "Переделка включена" : "Переделка выключена");
    } catch (e) {
      if (!alive.current) return;
      if (isReauth(e)) setReauth(true);
      setError(e instanceof ApiRequestError && e.code === "picture_price_unknown" ? "RouterAI не назвал цену картинки или она выше потолка. Картинки не включены." : notifyBotErrorText(e));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  if (loadError) return <ErrorState title="Не удалось загрузить расход на переделку" hint={loadError} onRetry={load} />;
  if (!state) return <LoadingBlock rows={2} label="Загружаем расход на переделку" />;
  const works = state.enabled && state.has_key;
  return (
    <section className="card stack" aria-labelledby="rewrite-h">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="rewrite-h">Клиенты переделывают посты</h2>
        <Badge tone={works ? "ok" : undefined}>{works ? "Работает" : state.enabled ? "Нужен ключ" : "Выключено"}</Badge>
      </div>
      <p className="small muted" style={{ margin: 0 }}>
        Клиент пишет, что изменить в черновике, нейросеть сразу дает новый текст. Предел на клиента: {rub(state.client_cap_kop)} и {state.client_asks} просьб в месяц.
      </p>
      <p style={{ margin: 0 }}>В этом месяце: {rub(state.month_kop)}, просьб {state.asks}, клиентов {state.clients}.</p>
      {!state.enabled && <p className="small muted" style={{ margin: 0 }}>Пока выключено, у клиентов этой кнопки нет. Включайте, когда в политике конфиденциальности сказано, что просьбы уходят зарубежной нейросети.</p>}
      {!state.has_key && <Banner kind="warn">Добавьте выше ключ RouterAI с адресом https://routerai.ru/api/v1. Без него у клиентов этой кнопки нет.</Banner>}
      {reauth && <TotpReauth text={REAUTH_TEXT} onDone={() => { setReauth(false); setError(null); }} />}
      {error && <Banner kind="crit">{error}</Banner>}
      <div className="row"><button type="button" className="btn sm" disabled={busy} onClick={() => void toggle(!state.enabled)}>{state.enabled ? "Выключить у всех" : "Включить"}</button></div>
      {state.pictures && (
        <div className="stack">
          <p style={{ margin: 0 }}>Картинки постов и статей по описанию клиента (рисует Google Gemini): {state.pictures.enabled ? `включены, одна до ${rub(state.pictures.kop ?? 0)}` : "выключены"}. Деньги и просьбы в том же пределе, работают вместе с переделкой.</p>
          <div className="row"><button type="button" className="btn sm" disabled={busy || (!state.pictures.enabled && !state.has_key)} onClick={() => void toggle(!state.pictures!.enabled, true)}>{state.pictures.enabled ? "Выключить картинки" : "Узнать цену и включить картинки"}</button></div>
        </div>
      )}
    </section>
  );
}
