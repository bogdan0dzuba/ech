import { useMe } from "../auth/session";
import { yandex } from "../setup";
import { Badge, fmtDate, PageHead } from "../ui/kit";
import { CONNECTION_STATUS } from "../ui/status";

export default function Settings() {
  const me = useMe();
  const ya = yandex(me);
  const st = CONNECTION_STATUS[ya?.status ?? "not_connected"];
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
          <div><dt className="muted">Проект</dt><dd style={{ margin: 0 }}>{me.client?.name ?? "нет данных"}</dd></div>
        </dl>
      </section>
      <section className="card stack" aria-labelledby="ya-h">
        <div className="panel-title">
          <h2 id="ya-h">Яндекс ID</h2>
          <Badge tone={st.tone}>{st.label}</Badge>
        </div>
        <p className="small muted">
          Права: {ya && ya.scopes.length ? ya.scopes.join(", ") : "нет данных"}. Обновлено: {fmtDate(ya?.updated_at)}.
        </p>
      </section>
    </>
  );
}
