import { useEffect } from "react";
import { useLocation, useSearchParams } from "react-router-dom";
import { useSession, useMe } from "../auth/session";
import { linkErrorText } from "../errors";
import { googleVisible } from "../google";
import { Banner, PageHead } from "../ui/kit";
import { AccountGroup } from "./Settings";

/** «Мой аккаунт»: личное сотрудника, когда открыт кабинет клиента. Там «Настройки» показывают только сайт клиента. */
export default function MyAccount() {
  const me = useMe();
  const { refresh } = useSession();
  const [params] = useSearchParams();
  const { hash } = useLocation();
  const linked = params.get("linked") === "yandex";
  const error = params.get("link_error");
  useEffect(() => {
    if (linked) void refresh();
  }, [linked, refresh]);
  useEffect(() => {
    const row = hash ? document.querySelector<HTMLDetailsElement>(`details[data-setting="${CSS.escape(hash.slice(1))}"]`) : null;
    if (row) row.open = true;
  }, [hash]);
  return (
    <div className="set">
      <PageHead title="Мой аккаунт" />
      {linked && <Banner kind="info">Яндекс ID привязан к аккаунту. Теперь можно входить через него.</Banner>}
      {error && <Banner kind="crit">{linkErrorText(error, { googleHint: googleVisible(me) })}</Banner>}
      <AccountGroup />
    </div>
  );
}
