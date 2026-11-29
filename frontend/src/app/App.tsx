import { useEffect, type ReactNode } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { AuthPage } from "./pages/Auth";
import { AddRecipeSheet } from "./pages/add/AddRecipeSheet";
import { Home } from "./pages/home/Home";
import { Placeholder } from "./pages/Placeholder";
import { RecordRoutes } from "./pages/record/RecordRoutes";
import { Review } from "./pages/review/Review";
import { Profile, Settings } from "./pages/settings/Settings";
import { RecorderSlot } from "./live/RecorderSlot";
import { useAuth } from "./state/auth";
import { useSettings } from "./state/settings";
import { ErrorBoundary, OfflineBanner, Toasts } from "./ui/feedback";
import { Spinner } from "./ui/controls";

function RequireAuth({ children }: { children: ReactNode }) {
  const { user, checked } = useAuth();
  const loc = useLocation();
  const settingsLoaded = useSettings((s) => s.loaded);
  useEffect(() => {
    if (user && !settingsLoaded) void useSettings.getState().load();
  }, [user, settingsLoaded]);
  if (!checked) return <main className="page"><Spinner /></main>;
  if (!user) return <Navigate to="/signin" replace state={{ from: loc.pathname }} />;
  return <>{children}</>;
}

export function AppRoutes({ pages }: { pages?: Partial<Record<string, ReactNode>> }) {
  const p = pages ?? {};
  return (
    <Routes>
      <Route path="/signin" element={<AuthPage mode="signin" />} />
      <Route path="/signup" element={<AuthPage mode="signup" />} />
      <Route path="/" element={<RequireAuth>{p.home ?? <Home addSheet={(open, close) => <AddRecipeSheet open={open} onClose={close} />} />}</RequireAuth>} />
      <Route path="/record/*" element={<RequireAuth>{p.record ?? <RecordRoutes liveSlots={{ recorder: (sid, snap) => <RecorderSlot sessionId={sid} snap={snap} /> }} />}</RequireAuth>} />
      <Route path="/review/:sessionId" element={<RequireAuth>{p.review ?? <Review />}</RequireAuth>} />
      <Route path="/settings" element={<RequireAuth>{p.settings ?? <Settings />}</RequireAuth>} />
      <Route path="/profile" element={<RequireAuth>{p.profile ?? <Profile />}</RequireAuth>} />
      <Route path="*" element={<RequireAuth><Placeholder title="Not found" /></RequireAuth>} />
    </Routes>
  );
}

export function App() {
  const load = useAuth((s) => s.load);
  useEffect(() => {
    void load();
  }, [load]);
  return (
    <ErrorBoundary>
      <BrowserRouter>
        <OfflineBanner />
        <AppRoutes />
        <Toasts />
      </BrowserRouter>
    </ErrorBoundary>
  );
}
