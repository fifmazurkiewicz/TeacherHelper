import { lazy } from "react";
import { Routes, Route, Navigate } from "react-router-dom";
import { ProtectedLayout } from "./components/ProtectedLayout";
import { RouteBoundary } from "./components/RouteBoundary";
import LoginPage from "./pages/LoginPage";

const AssistantPage = lazy(() => import("./pages/AssistantPage"));
const MaterialsPage = lazy(() => import("./pages/MaterialsPage"));
const ProfilePage = lazy(() => import("./pages/ProfilePage"));
const AdminMonitoringPage = lazy(() => import("./pages/AdminMonitoringPage"));
const AdminUsersPage = lazy(() => import("./pages/AdminUsersPage"));
const PrivacyPage = lazy(() => import("./pages/PrivacyPage"));

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/register" element={<Navigate to="/login" replace />} />
      <Route path="/privacy" element={<RouteBoundary><PrivacyPage /></RouteBoundary>} />
      <Route element={<ProtectedLayout />}>
        <Route path="/assistant" element={<AssistantPage />} />
        <Route path="/materials" element={<MaterialsPage />} />
        <Route path="/profile" element={<ProfilePage />} />
        <Route path="/admin/monitoring" element={<AdminMonitoringPage />} />
        <Route path="/admin/users" element={<AdminUsersPage />} />
      </Route>
      <Route path="*" element={<Navigate to="/assistant" replace />} />
    </Routes>
  );
}
