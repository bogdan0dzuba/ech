import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import AdminAiKeysRoute from "./admin/AdminRoute";
import { RequireAuth } from "./auth/session";
import Brief from "./screens/Brief";
import Connect from "./screens/Connect";
import Guide from "./screens/Guide";
import Home from "./screens/Home";
import Layout from "./screens/Layout";
import Login from "./screens/Login";
import Settings from "./screens/Settings";
import { ToastHost } from "./ui/kit";

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route element={<RequireAuth />}>
          <Route element={<Layout />}>
            <Route index element={<Home />} />
            <Route path="connect" element={<Connect />} />
            <Route path="brief" element={<Brief />} />
            <Route path="guides/:id" element={<Guide />} />
            <Route path="settings" element={<Settings />} />
            <Route path="admin/ai-keys" element={<AdminAiKeysRoute />} />
          </Route>
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
      <ToastHost />
    </BrowserRouter>
  );
}
