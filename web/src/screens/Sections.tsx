import { Link, Navigate, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { ScrollTabs } from "../ui/ScrollTabs";
import { InTabs, PageHead } from "../ui/kit";
import { useMe } from "../auth/session";
import { readOnly } from "../roles";

/**
 * Разделы с вкладками (решение 134, docs/SERVICE-CABINET.md, раздел 3). Из «Статей» можно перейти к плану месяца.
 * «Настройки» объединяют аккаунт, анкету о компании и уведомления. Адреса вкладок прежние,
 * старые ссылки (письма, помощь, мастер подключения) открываются как раньше.
 */
interface Tab {
  to: string;
  label: string;
}

const SETTINGS_TABS: Tab[] = [
  { to: "/settings", label: "Аккаунт" },
  { to: "/brief", label: "О компании" },
  { to: "/notifications", label: "Уведомления" },
];

function Section({ title, tabs }: { title: string; tabs: Tab[] }) {
  return (
    <div className="stack-lg">
      <PageHead title={title} />
      <nav className="tabs" aria-label={title}>
        {tabs.map((t) => (
          <NavLink key={t.to} to={t.to} end>
            {t.label}
          </NavLink>
        ))}
      </nav>
      {/* заголовок экрана вкладки остается только для чтения с экрана: крупно его рисует раздел */}
      <InTabs.Provider value={true}>
        <div className="stack">
          <Outlet />
        </div>
      </InTabs.Provider>
    </div>
  );
}

export function ArticlesSection() {
  const loc = useLocation();
  const navigate = useNavigate();
  const published = loc.pathname.replace(/\/$/, "") === "/published";
  const strategy = loc.pathname.replace(/\/$/, "") === "/strategy";
  const params = new URLSearchParams(loc.search);
  // Сохраненные ссылки, включая возврат из карточки, открывают тот же список без запроса рабочих статей.
  if (!published && !strategy && params.get("section") === "published") {
    params.delete("section");
    return <Navigate replace to={{ pathname: "/published", search: params.toString(), hash: loc.hash }} />;
  }
  if (strategy) return <div className="stack"><Link to="/articles">К статьям</Link><Outlet /></div>;
  const selected = published ? "published" : params.get("section") === "drafts" ? "drafts" : "work";
  return (
    <div className="stack-lg">
      <PageHead title="Статьи"><Link className="btn sm" to="/strategy">План месяца</Link></PageHead>
      <ScrollTabs label="Раздел статей" idPrefix="articles-section" controls="articles-panel"
        value={selected} items={[{ id: "work", label: "В работе" }, { id: "drafts", label: "Черновики" }, { id: "published", label: "Опубликованы" }]}
        onChange={(id) => { if (id !== selected) navigate(id === "work" ? "/articles" : id === "drafts" ? "/articles?section=drafts" : "/published"); }} />
      <InTabs.Provider value={true}>
        <div id="articles-panel" role="tabpanel" aria-labelledby={`articles-section-${selected}`} className="stack">
          <Outlet />
        </div>
      </InTabs.Provider>
    </div>
  );
}

export function SettingsSection() {
  // чужой кабинет: вкладки только о сайте клиента; уведомления настраивает сам владелец
  const foreign = readOnly(useMe());
  const tabs = foreign ? SETTINGS_TABS.filter((t) => t.to !== "/notifications").map((t) => (t.to === "/settings" ? { ...t, label: "Сайт" } : t)) : SETTINGS_TABS;
  return <Section title="Настройки" tabs={tabs} />;
}
