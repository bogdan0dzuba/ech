import { lazy, Suspense } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { RequireAdmin, RequireAuth } from "./auth/session";
import Audit, { AuditReport } from "./screens/Audit";
import ArticleView from "./screens/ArticleView";
import AiVisibility from "./screens/AiVisibility";
import Analytics from "./screens/Analytics";
import Articles from "./screens/Articles";
import Published from "./screens/Published";
import Brief from "./screens/Brief";
import Connect from "./screens/Connect";
import Guide from "./screens/Guide";
import Handoff from "./screens/Handoff";
import Help from "./screens/Help";
import Home from "./screens/Home";
import Layout from "./screens/Layout";
import Login from "./screens/Login";
import Notify from "./screens/Notify";
import Settings from "./screens/Settings";
import { ArticlesSection, SettingsSection } from "./screens/Sections";
import SiteHealth from "./screens/SiteHealth";
import SiteEdit from "./screens/SiteEdit";
import SitePlan from "./screens/SitePlan";
import Strategy from "./screens/Strategy";
import { LoadingBlock, ToastHost } from "./ui/kit";

// Админка в отдельном чанке: клиент его не скачивает (грузится только после проверки роли).
const AdminApp = lazy(() => import("./admin/AdminApp"));

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/login" element={<Login />} />
        {/* задание помощнику по ссылке без входа: данные только в части адреса после #, на сервер не уходят */}
        <Route path="/handoff" element={<Handoff />} />
        <Route element={<RequireAuth />}>
          <Route element={<Layout />}>
            <Route index element={<Home />} />
            {/* шесть разделов меню клиента (решение 134): Главная, Аналитика, Нейросети, Статьи, Подключения, Настройки */}
            <Route path="analytics" element={<Analytics />} />
            <Route path="ai" element={<AiVisibility />} />
            <Route element={<ArticlesSection />}>
              <Route path="articles" element={<Articles />} />
              <Route path="strategy" element={<Strategy />} />
              <Route path="published" element={<Published />} />
            </Route>
            <Route path="articles/:id" element={<ArticleView />} />
            <Route element={<SettingsSection />}>
              <Route path="settings" element={<Settings />} />
              <Route path="brief" element={<Brief />} />
              <Route path="notifications" element={<Notify />} />
            </Route>
            <Route path="connect" element={<Connect />} />
            {/* «Работа по сайту» (для команды; клиенту по прямой ссылке): здоровье, план оптимизации, правка, аудит */}
            <Route path="audit" element={<Audit />} />
            <Route path="audit/:id" element={<AuditReport />} />
            <Route path="health" element={<SiteHealth />} />
            <Route path="plan" element={<SitePlan />} />
            <Route path="edit" element={<SiteEdit />} />
            <Route path="guides/:id" element={<Guide />} />
            <Route path="help" element={<Help />} />
            <Route path="admin/*" element={<RequireAdmin />}>
              <Route
                path="*"
                element={
                  <Suspense fallback={<LoadingBlock rows={3} />}>
                    <AdminApp />
                  </Suspense>
                }
              />
            </Route>
          </Route>
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
      <ToastHost />
    </BrowserRouter>
  );
}
