import { useEffect } from "react";
import { useLocation } from "react-router-dom";
import { Banner, PageHead } from "../ui/kit";
import { AccountGroup, useLinkReturn } from "./Settings";

/** «Мой аккаунт»: личное сотрудника, когда открыт кабинет клиента. Там «Настройки» показывают только сайт клиента. */
export default function MyAccount() {
  const { hash } = useLocation();
  const notice = useLinkReturn(true);
  useEffect(() => {
    const row = hash ? document.querySelector<HTMLDetailsElement>(`details[data-setting="${hash.slice(1).replace(/[^a-z-]/g, "")}"]`) : null;
    if (row) row.open = true;
  }, [hash]);
  return (
    <div className="set">
      <PageHead title="Мой аккаунт" />
      {notice && <Banner kind={notice.ok ? "info" : "crit"}>{notice.text}</Banner>}
      <AccountGroup />
    </div>
  );
}
