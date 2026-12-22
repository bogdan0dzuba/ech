import { Badge } from "../ui/kit";
import { PURPOSE, ROW_STATE, type GuideRecord, type RowState } from "../dnsGuide";
import { CopyButton } from "./ProviderGuide";
import { withContact } from "../ui/contact";

function Value({ value, what }: { value: string; what: string }) {
  return (
    <div className="dns-val">
      <span className="mono">{value}</span>
      <CopyButton value={value} what={what} />
    </div>
  );
}

/**
 * Одна запись домена «как в панели»: Тип, Имя (короткое и полное), Значение, у Cloudflare еще прокси. Состояние проверки
 * стоит прямо у записи. Значения копируются как есть; технические названия здесь допустимы, это поля панели.
 */
export function DnsRecordCard({
  rec,
  n,
  total,
  zone,
  state,
  hint,
  cloudflare,
}: {
  rec: GuideRecord;
  n: number;
  total: number;
  zone: string | null;
  state?: RowState;
  hint?: string | null;
  cloudflare?: boolean;
}) {
  const st = state ? ROW_STATE[state] : null;
  const short = rec.short && rec.short !== rec.full ? rec.short : null;
  return (
    <div className="dns-rec" data-record={rec.key}>
      <div className="row-between">
        <b className="small">
          {total > 1 ? `Запись ${n} из ${total}. ` : ""}
          {PURPOSE[rec.key]}
        </b>
        {st && (
          <Badge tone={st.tone} plain={!st.tone}>
            {st.label}
          </Badge>
        )}
      </div>
      {hint && <p className={`small dns-hint ${st?.tone ?? ""}`}>{withContact(hint)}</p>}
      <dl className="dns-fields small">
        <dt>Тип</dt>
        <dd>
          <span className="mono dns-type">{rec.type}</span>
        </dd>
        <dt>Имя</dt>
        <dd className="stack" style={{ gap: 6 }}>
          <Value value={short ?? rec.full} what={`имя записи ${rec.type}`} />
          {short && zone && (
            <span className="muted xs">
              Если панель просит полное имя: <span className="mono">{rec.full}</span> <CopyButton value={rec.full} what={`полное имя записи ${rec.type}`} />
            </span>
          )}
        </dd>
        <dt>Значение</dt>
        <dd className="stack" style={{ gap: 6 }}>
          <Value value={rec.value} what={`значение записи ${rec.type}`} />
          {rec.key === "cname" && <span className="muted xs">Если панель не принимает точку в конце, уберите ее.</span>}
        </dd>
        {cloudflare && rec.key !== "txt" && (
          <>
            <dt>Прокси</dt>
            <dd>
              <b>Выключить:</b> облако серое, «DNS only».
            </dd>
          </>
        )}
      </dl>
    </div>
  );
}
