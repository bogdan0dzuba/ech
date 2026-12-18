// Карточка клиента в админке, раздел «О компании» (решение 935, раздел 6.6, пакет П3): что система нашла на сайте и что
// подтвердил клиент, запуски изучения с кодами причин и версией правил, отброшенное числом, журнал подтверждений (поля без
// значений), предложения изменений. Только чтение, для админа и поддержки. Хеш, одобрение и выгрузки облачного брифа
// остаются в «Действиях» (BriefPublicPanel): клиенту технических сведений больше не показываем.
import { useApi } from "../../api/context";
import { ApiRequestError, type AdminCompanyProfile } from "../../api/types";
import { analysisLine, fieldLabel, markOf } from "../../companyForm";
import { errorText } from "../../errors";
import { fmtDate, LoadingBlock, useAsync } from "../../ui/kit";

const DROPPED: Record<string, string> = { injection: "признаки указаний для ИИ", pii: "личные данные", hidden: "скрытый текст" };
const TRIGGER: Record<string, string> = { site_saved: "после сохранения сайта", start: "первый запуск из кабинета", refresh: "«Обновить информацию с сайта»" };

export function CompanyProfileAdmin({ id }: { id: string }) {
  const api = useApi();
  // Через Promise: у заглушек API без этого метода (тесты других разделов карточки) ошибка остается ошибкой раздела, а не карточки.
  const q = useAsync(() => Promise.resolve().then(() => api.getAdminCompanyProfile(id)), [api, id]);
  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем «О компании»" />;
  if (q.status === "error") {
    const off = q.error instanceof ApiRequestError && q.error.code === "feature_off";
    return <p className="small muted">{off ? "Для клиента «О компании» с сайта не включено: у него прежняя анкета (выключатель ECHO_COMPANY_PROFILE)." : `Не загрузилось: ${errorText(q.error)}`}</p>;
  }
  return <View d={q.data} />;
}

function View({ d }: { d: AdminCompanyProfile }) {
  const p = d.profile;
  const dropped = Object.entries(d.dropped).filter(([, n]) => n > 0);
  return (
    <div className="stack cl-tight">
      <p className="small">
        {analysisLine(p.analysis).text}. Подтверждено клиентом: {p.confirmed_at ? fmtDate(p.confirmed_at) : "еще нет"}
        {p.needs_confirm ? ", есть неподтвержденное" : ""}. Предложений с сайта ждет решения: {p.changes_pending}.
      </p>
      {p.required_missing.length > 0 && <p className="small muted">Не заполнено обязательное: {p.required_missing.map(fieldLabel).join(", ")}.</p>}

      <h3 className="small">Значения</h3>
      <ul className="small" aria-label="Значения «О компании»">
        {p.fields.map((f) => (
          <li key={f.id}>
            <b>{fieldLabel(f.id)}</b>
            {f.collapsed ? " (Дополнительно)" : ""}:{" "}
            {f.items.length === 0
              ? "не нашли на сайте"
              : f.items.map((i, n) => (
                  <span key={i.id}>
                    {n > 0 ? "; " : ""}
                    {i.text}
                    {i.conflict ? ` (варианты: ${i.conflict.map((c) => c.text).join(" / ")})` : ""} <span className="muted">[{markOf(i).text.toLowerCase().replace("вами", "клиентом")}{i.sensitive ? ", чувствительное" : ""}{i.sources[0]?.page_title ? `, страница «${i.sources[0].page_title}»` : ""}]</span>
                  </span>
                ))}
          </li>
        ))}
      </ul>

      {p.questions.length > 0 && (
        <>
          <h3 className="small">Ответы на вопросы</h3>
          <ul className="small">
            {p.questions.map((qq) => {
              const chosen = qq.options.filter((o) => o.preselected).map((o) => o.label);
              return (
                <li key={qq.id}>
                  {qq.text} <b>{chosen.length ? chosen.join(", ") : "нет ответа"}</b>
                </li>
              );
            })}
          </ul>
        </>
      )}

      <h3 className="small">Запуски изучения сайта</h3>
      {d.runs.length === 0 ? (
        <p className="small muted">Запусков еще не было.</p>
      ) : (
        <ul className="small">
          {d.runs.map((r, n) => (
            <li key={n}>
              {fmtDate(r.started_at)}: <code>{r.status}</code>
              {r.reason ? (
                <>
                  {" "}
                  (<code>{r.reason}</code>
                  {r.reason_text ? `, ${r.reason_text}` : ""})
                </>
              ) : null}
              , страниц {r.pages_read}, сведений {r.facts}, правила версии {r.extractor_version ?? "нет данных"}
              {r.trigger ? `, ${TRIGGER[r.trigger] ?? r.trigger}` : ""}
            </li>
          ))}
        </ul>
      )}
      <p className="small muted">
        Отброшено при извлечении: {dropped.length ? dropped.map(([k, n]) => `${DROPPED[k] ?? k}: ${n}`).join(", ") : "ничего"}.
      </p>

      <h3 className="small">Журнал подтверждений</h3>
      {d.confirms.length === 0 ? (
        <p className="small muted">Клиент еще не подтверждал.</p>
      ) : (
        <ul className="small">
          {d.confirms.map((c, n) => (
            <li key={n}>
              {fmtDate(c.confirmed_at)}, {c.by ?? "человек удален"}: {c.fields.map(fieldLabel).join(", ")}
            </li>
          ))}
        </ul>
      )}

      {d.changes.length > 0 && (
        <>
          <h3 className="small">Предложения с сайта, ждут решения клиента</h3>
          <ul className="small">
            {d.changes.map((c) => (
              <li key={c.id}>
                {fieldLabel(c.field)}: {c.action === "add" ? `добавить «${c.new_text}»` : c.action === "remove" ? `убрать «${c.old_text}»` : `заменить «${c.old_text}» на «${c.new_text}»`}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
