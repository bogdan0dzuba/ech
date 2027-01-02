import { lazy, Suspense } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { RequireAdmin, RequireAuth } from "./auth/session";
import Audit, { AuditReport } from "./screens/Audit"; // нужен каркасу: плашка отложенного отчета
import Layout from "./screens/Layout";
import Login from "./screens/Login";
import { LOAD, needed, screen } from "./screenLoad";
import { ArticlesSection, SettingsSection } from "./screens/Sections";
import { LoadingBlock, ToastHost } from "./ui/kit";
import VersionWatch from "./VersionWatch";

// Экраны отдельными файлами (screenLoad.ts): вход и каркас кабинета сразу, экран по адресу
const Home = screen(LOAD.overview, (m) => m.default);
const SitesScreen = screen(LOAD.sites, (m) => m.SitesScreen);
const Analytics = screen(LOAD.analytics, (m) => m.default);
const MonthlyReportPage = screen(LOAD.month, (m) => m.default);
const WeeklyReportPage = screen(LOAD.week, (m) => m.default);
const AiVisibility = screen(LOAD.ai, (m) => m.default);
const Articles = screen(LOAD.articles, (m) => m.default);
const ArticleView = screen(LOAD.article, (m) => m.default);
const Strategy = screen(LOAD.strategy, (m) => m.default);
const Published = screen(LOAD.published, (m) => m.default);
const Settings = screen(LOAD.settings, (m) => m.default);
const MyAccount = screen(LOAD.account, (m) => m.default);
const CompanyProfileScreen = screen(LOAD.brief, (m) => m.default);
const Notify = screen(LOAD.notifications, (m) => m.default);
const Connect = screen(LOAD.connect, (m) => m.default);
const SiteHealth = screen(LOAD.health, (m) => m.default);
const SitePlan = screen(LOAD.plan, (m) => m.default);
const SiteEdit = screen(LOAD.edit, (m) => m.default);
const Guide = screen(LOAD.guides, (m) => m.default);
const Help = screen(LOAD.help, (m) => m.default);
// Админка в отдельном чанке: клиент его не скачивает (грузится только после проверки роли).
const AdminApp = lazy(() => needed(() => import("./admin/AdminApp")));

export default function App() {
  return (
    // без отложенного перехода: пока файл экрана в пути, меню и адрес уже новые, на месте экрана заглушка
    <BrowserRouter useTransitions={false}>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route element={<RequireAuth />}>
          <Route element={<Layout />}>
            <Route index element={<Home />} />
            <Route path="sites" element={<SitesScreen />} />
            <Route path="overview" element={<Home />} />
            <Route path="analytics" element={<Analytics />} />
            <Route path="analytics/months/:month" element={<MonthlyReportPage />} />
            <Route path="analytics/weeks/:week" element={<WeeklyReportPage />} />
            <Route path="ai" element={<AiVisibility />} />
            <Route element={<ArticlesSection />}>
              <Route path="articles" element={<Articles />} />
              <Route path="strategy" element={<Strategy />} />
              <Route path="published" element={<Published />} />
            </Route>
            <Route path="articles/:id" element={<ArticleView />} />
            <Route element={<SettingsSection />}>
              <Route path="settings" element={<Settings />} />
              {/* «О компании»: при включенном выключателе черновик с сайта (решение 935), иначе прежняя анкета */}
              <Route path="brief" element={<CompanyProfileScreen />} />
              <Route path="notifications" element={<Notify />} />
            </Route>
            <Route path="account" element={<MyAccount />} />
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
      <VersionWatch />
    </BrowserRouter>
  );
}
