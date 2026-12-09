import { useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { beginConnect } from "../auth/login";
import { isOwner } from "../roles";
import { useMe, useSession } from "../auth/session";
import { errorText } from "../errors";
import { GUIDE, guideUrl } from "../guides";
import { yandex } from "../setup";
import { Badge, Banner, fmtDate, PageHead, toast } from "../ui/kit";
import { CONNECTION_STATUS } from "../ui/status";

export default function Settings() {
  const me = useMe();
  const ya = yandex(me);
  const st = CONNECTION_STATUS[ya?.status ?? "not_connected"];
  const api = useApi();
  const { refresh } = useSession();
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const owner = isOwner(me);
  const active = ya?.status === "connected" || ya?.status === "action_required" || ya?.status === "error";

  async function reconnect() {
    setError(null);
    try {
      await beginConnect(api);
    } catch (e) {
      setError(errorText(e));
    }
  }

  async function revoke() {
    setBusy(true);
    setError(null);
    try {
      await api.revokeYandex();
      await refresh();
      setConfirm(false);
      toast("Доступ отозван у нас: токены стерты");
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHead title="Настройки" sub="Аккаунт и подключения." />
      <section className="card stack" aria-labelledby="acc-h">
        <div className="panel-title">
          <h2 id="acc-h">Аккаунт</h2>
        </div>
        <dl className="stack small" style={{ margin: 0 }}>
          <div><dt className="muted">Имя</dt><dd style={{ margin: 0 }}>{me.user.display_name}</dd></div>
          <div><dt className="muted">Логин Яндекса</dt><dd style={{ margin: 0 }}>{me.user.yandex_login}</dd></div>
          <div><dt className="muted">Проект</dt><dd style={{ margin: 0 }}>{me.client.name}</dd></div>
        </dl>
      </section>
      <section className="card stack" aria-labelledby="ya-h">
        <div className="panel-title">
          <h2 id="ya-h">Яндекс ID</h2>
          <Badge tone={st.tone}>{st.label}</Badge>
        </div>
        <p className="small muted">
          Права: {ya && ya.scopes.length ? ya.scopes.join(", ") : "нет данных"}. Обновлено: {fmtDate(ya?.updated_at)}. Проверка доступа: {fmtDate(ya?.checked_at)}.
        </p>
        {error && <Banner kind="crit">{error}</Banner>}
        {!owner && <Banner kind="info">Подключение Яндекса меняет только владелец клиента.</Banner>}
        {owner && !confirm && (
          <div className="row">
            {active && (
              <button className="btn danger" onClick={() => setConfirm(true)}>
                Отозвать доступ
              </button>
            )}
            {(!active || ya?.status !== "connected") && (
              <button className="btn primary" onClick={() => void reconnect()}>
                Подключить Метрику и Вебмастер
              </button>
            )}
          </div>
        )}
        {confirm && (
          <Banner kind="warn">
            <b>Отозвать доступ у нас?</b> Мы сотрем сохраненные токены, данные Метрики и Вебмастера перестанут обновляться. Отзыв у самого Яндекса вы делаете в настройках Яндекс ID:{" "}
            <Link to={guideUrl(GUIDE.yandexLogin)}>как это сделать</Link>.
            <span className="row" style={{ marginTop: 10 }}>
              <button className="btn danger sm" onClick={() => void revoke()} disabled={busy}>
                {busy ? "Отзываем…" : "Да, отозвать"}
              </button>
              <button className="btn ghost sm" onClick={() => setConfirm(false)} disabled={busy}>
                Не отзывать
              </button>
            </span>
          </Banner>
        )}
      </section>
    </>
  );
}
