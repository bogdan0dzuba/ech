import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { EmailCodeForm } from "../auth/EmailCodeForm";
import { beginConnect, beginLink } from "../auth/login";
import { isOwner } from "../roles";
import { useMe, useSession } from "../auth/session";
import { emailErrorText, errorText, linkErrorText } from "../errors";
import { GUIDE, guideUrl } from "../guides";
import { googleVisible } from "../google";
import { EMAIL_USER_YANDEX_HINT, needsYandexHint, yandex } from "../setup";
import { Badge, Banner, fmtDate, PageHead, toast } from "../ui/kit";
import { CONNECTION_STATUS } from "../ui/status";
import { BlogConnect } from "./BlogConnect";
import { DeletionCard } from "./DeletionCard";
import { GoogleCard } from "./GoogleAccess";
import { LeadGoalsCard } from "./LeadGoals";
import { PackageCard } from "./PackageCard";
import { PublishingCard } from "./PublishingCard";
import "../styles/flat.css";
import "../styles/settings.css";

/** Права Яндекса простыми словами (Issue #569). Незнакомый код показываем как есть: не выдумываем, что он значит. */
const YANDEX_SCOPE: Record<string, string> = {
  "login:info": "имя и логин",
  "login:email": "почта",
  "metrika:read": "чтение Метрики",
  "webmaster:hostinfo": "чтение Вебмастера",
  "webmaster:verify": "статистика Вебмастера и подтверждение прав",
};
export const scopesText = (scopes: string[]): string => (scopes.length ? scopes.map((x) => YANDEX_SCOPE[x] ?? x).join(", ") : "нет данных");

export default function Settings() {
  const me = useMe();
  const ya = yandex(me);
  const st = CONNECTION_STATUS[ya?.status ?? "not_connected"];
  const api = useApi();
  const { refresh } = useSession();
  const [confirm, setConfirm] = useState(false);
  const [confirmAll, setConfirmAll] = useState(false);
  const [allBusy, setAllBusy] = useState(false);
  const [allError, setAllError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const owner = isOwner(me);
  const [linkBusy, setLinkBusy] = useState(false);
  const [linkError, setLinkError] = useState<string | null>(null);
  const [emailOpen, setEmailOpen] = useState(false);
  const [emailDone, setEmailDone] = useState<string | null>(null);
  // Почту можно привязать, только если вход по почте включен на сервере (иначе код не придет).
  const [emailOn, setEmailOn] = useState(false);
  useEffect(() => {
    let alive = true;
    void api.authMethods().then((m) => alive && setEmailOn(m.email));
    return () => {
      alive = false;
    };
  }, [api]);
  // Возврат с привязки Яндекс ID: ?linked=yandex или ?link_error=<код>. Читаем один раз и убираем из адреса.
  const [params, setParams] = useSearchParams();
  // При отказе слияния аккаунтов подсказываем про Google, только если Google в кабинете есть.
  const googleHint = googleVisible(me);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => {
    const err = params.get("link_error");
    if (params.get("linked") === "yandex" && params.get("merged") === "1") {
      setNotice({
        ok: true,
        text: "Этот Яндекс ID уже был в другом вашем аккаунте, и мы объединили их: вы работаете в аккаунте с данными, пустой аккаунт удален. Если входили по почте, привяжите почту здесь заново.",
      });
      void refresh();
    } else if (params.get("linked") === "yandex") {
      setNotice({ ok: true, text: "Яндекс ID привязан к аккаунту. Теперь можно входить через него." });
      void refresh();
    } else if (err) setNotice({ ok: false, text: linkErrorText(err, { googleHint }) ?? "" });
    else return;
    const rest = new URLSearchParams(params);
    rest.delete("linked");
    rest.delete("link_error");
    rest.delete("merged");
    setParams(rest, { replace: true });
  }, [params, setParams, refresh, googleHint]);

  async function linkYandex() {
    setLinkBusy(true);
    setLinkError(null);
    try {
      await beginLink(api);
    } catch (e) {
      setLinkError(emailErrorText(e));
      setLinkBusy(false);
    }
  }
  const active = ya?.status === "connected" || ya?.status === "action_required" || ya?.status === "error";

  async function reconnect() {
    setError(null);
    try {
      await beginConnect(api);
    } catch (e) {
      setError(errorText(e));
    }
  }

  async function logoutAll() {
    setAllBusy(true);
    setAllError(null);
    try {
      await api.logoutAll();
      await refresh(); // сессии больше нет: экран входа
    } catch (e) {
      setAllError(errorText(e));
      setAllBusy(false);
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
    <div className="scr scr-settings">
      <PageHead title="Аккаунт и вход" sub="Аккаунт, вход и разрешения." />
      {notice && <Banner kind={notice.ok ? "info" : "crit"}>{notice.text}</Banner>}
      <p className="grp-title" id="grp-login">Вход и безопасность</p>
      <div className="grp" role="group" aria-labelledby="grp-login">
      <section className="card stack" aria-labelledby="acc-h">
        <div className="panel-title">
          <h2 id="acc-h">Аккаунт</h2>
        </div>
        <dl className="kvl small">
          <div><dt className="muted">Имя</dt><dd>{me.user.display_name}</dd></div>
          <div><dt className="muted">Логин Яндекса</dt><dd>{me.user.yandex_login ?? "не привязан"}</dd></div>
          <div><dt className="muted">Почта</dt><dd>{me.user.email ?? "не привязана"}</dd></div>
          <div><dt className="muted">Проект</dt><dd>{me.client.name}</dd></div>
          <div><dt className="muted">Код проекта для поддержки</dt><dd><code>{me.client.slug}</code></dd></div>
        </dl>
      </section>
      <section className="card stack" aria-labelledby="login-h">
        <div className="panel-title">
          <h2 id="login-h">Способы входа</h2>
        </div>
        <p className="small muted">Входите тем способом, которым регистрировались: иначе получится второй аккаунт. Привяжите второй способ, и войти можно будет любым.</p>
        <div className="row-between">
          <div>
            <b>Яндекс ID</b>
            <p className="small muted">{me.user.yandex_linked ? `Привязан${me.user.yandex_login ? `: ${me.user.yandex_login}` : ""}` : "Не привязан"}</p>
          </div>
          {!me.user.yandex_linked && (
            <button className="btn" onClick={() => void linkYandex()} disabled={linkBusy}>
              {linkBusy ? "Переходим в Яндекс…" : "Привязать Яндекс ID"}
            </button>
          )}
        </div>
        {linkError && <Banner kind="crit">{linkError}</Banner>}
        <div className="row-between">
          <div>
            <b>Почта</b>
            <p className="small muted">{me.user.email ? `Привязана: ${me.user.email}` : "Не привязана"}</p>
          </div>
          {!emailOpen && emailOn && (
            <button className="btn" onClick={() => { setEmailOpen(true); setEmailDone(null); }}>
              {me.user.email ? "Сменить почту" : "Привязать почту"}
            </button>
          )}
        </div>
        {emailDone && <Banner kind="info">{emailDone}</Banner>}
        {emailOpen && emailOn && (
          <EmailCodeForm
            idp="acc"
            googleHint={googleHint}
            startLabel="Получить код"
            submitLabel="Подтвердить почту"
            onCancel={() => setEmailOpen(false)}
            onStart={(email) => api.startAccountEmail(email)}
            onVerify={async (code) => {
              const r = await api.verifyAccountEmail(code);
              setEmailOpen(false);
              setEmailDone(
                r.merged
                  ? "Эта почта была в другом вашем аккаунте, и мы объединили их: вы работаете в аккаунте с данными, пустой удален. Если входили через Яндекс, привяжите его здесь заново."
                  : "Почта привязана.",
              );
              await refresh();
            }}
          >
            <p className="xs faint">Если письмо не пришло за пару минут, проверьте папку «Спам». Новый код можно запросить через минуту.</p>
          </EmailCodeForm>
        )}
      </section>
      <section className="card stack" aria-labelledby="sess-h">
        <div className="panel-title">
          <h2 id="sess-h">Сессии</h2>
        </div>
        <p className="small muted">Если вы входили с чужого или потерянного устройства, закройте все сессии: везде придется войти заново.</p>
        {allError && <Banner kind="crit">{allError}</Banner>}
        {!confirmAll ? (
          <div className="row">
            <button className="btn" onClick={() => setConfirmAll(true)}>
              Выйти на всех устройствах
            </button>
          </div>
        ) : (
          <Banner kind="warn">
            <b>Закрыть все сессии?</b> Вы выйдете и здесь.
            <span className="row" style={{ marginTop: 10 }}>
              <button className="btn danger sm" onClick={() => void logoutAll()} disabled={allBusy}>
                {allBusy ? "Закрываем…" : "Да, выйти везде"}
              </button>
              <button className="btn ghost sm" onClick={() => setConfirmAll(false)} disabled={allBusy}>
                Отмена
              </button>
            </span>
          </Banner>
        )}
      </section>
      </div>
      <p className="grp-title" id="grp-pub">Публикации и тариф</p>
      <div className="grp" role="group" aria-labelledby="grp-pub">
        <PublishingCard />
        {me.site && <BlogConnect />}
        <PackageCard />
      </div>
      <p className="grp-title" id="grp-access">Доступы к сервисам</p>
      <div className="grp" role="group" aria-labelledby="grp-access">
      <section className="card stack" aria-labelledby="ya-h">
        <div className="panel-title">
          <h2 id="ya-h">Яндекс ID</h2>
          <Badge tone={st.tone}>{st.label}</Badge>
        </div>
        <p className="small muted">
          Доступ: {scopesText(ya?.scopes ?? [])}. Проверен: {fmtDate(ya?.checked_at)}.
        </p>
        {error && <Banner kind="crit">{error}</Banner>}
        {needsYandexHint(me) && <p className="small muted">{EMAIL_USER_YANDEX_HINT}</p>}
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
      <LeadGoalsCard />
      <GoogleCard />
      {/* разрешение нам править сайт живет в «Настройках» (решение 134, раздел 3); сам экран правок у команды */}
      {me.site?.engine === "wordpress" && (
        <section className="card stack" aria-labelledby="edit-h">
          <div className="panel-title">
            <h2 id="edit-h">Правки наших записей на сайте</h2>
          </div>
          <p className="small muted">Разрешение нам исправлять заголовок и краткое описание записей, которые опубликовал Echo AI на вашем сайте WordPress. Каждую правку вы согласуете, ее можно откатить; страницы, меню, тема и плагины не затрагиваются.</p>
          <div>
            <Link className="btn sm" to="/edit">
              Открыть разрешение и правки
            </Link>
          </div>
        </section>
      )}
      </div>
      <DeletionCard />
    </div>
  );
}
