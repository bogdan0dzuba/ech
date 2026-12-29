import { Link } from "react-router-dom";
import { useMe } from "../../auth/session";
import { isTeam } from "../../roles";

/** «Работа по сайту» у команды лежит в меню аккаунта: аудит и план открываются и с «Обзора» (Issue #137). */
export function WorkLinks() {
  const me = useMe();
  if (!isTeam(me) || !me.site) return null;
  return (
    <nav className="row" aria-label="Работа по сайту">
      <Link className="btn sm" to="/audit">Аудит сайта</Link>
      <Link className="btn sm" to="/plan">План оптимизации</Link>
    </nav>
  );
}
