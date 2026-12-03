import { useEffect, useRef, type ReactNode } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { AuthPage } from "./pages/Auth";
import { AudioCheck } from "./pages/audio/AudioCheck";
import { CameraTest } from "./pages/camera/CameraTest";
import { DebugTimers } from "./pages/debug/DebugTimers";
import { AddRecipeSheet } from "./pages/add/AddRecipeSheet";
import { Home } from "./pages/home/Home";
import { Placeholder } from "./pages/Placeholder";
import { RecordRoutes } from "./pages/record/RecordRoutes";
import { Review } from "./pages/review/Review";
import { Containers } from "./pages/settings/Containers";
import { Profile, Settings } from "./pages/settings/Settings";
import { RecorderSlot } from "./live/RecorderSlot";
import { useAuth } from "./state/auth";
import { useSettings } from "./state/settings";
import { ErrorBoundary, OfflineBanner, Toasts } from "./ui/feedback";
import { Button, Spinner } from "./ui/controls";

function RequireAuth({ children }: { children: ReactNode }) {
  const { user, checked, unreachable, load } = useAuth();
  const loc = useLocation();
  const settingsLoaded = useSettings((s) => s.loaded);
  useEffect(() => {
    if (user && !settingsLoaded) void useSettings.getState().load();
  }, [user, settingsLoaded]);
  if (!checked && unreachable) {
    return (
      <main className="page narrow-page stack" role="alert">
        <h1>The server isn&apos;t answering</h1>
        <p>The app is waiting for its server. If you started it with <code>make dev</code>, check that terminal for an error, then try again.</p>
        <Button variant="primary" onClick={() => void load()}>Try again</Button>
      </main>
    );
  }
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
      <Route path="/audio-check" element={<AudioCheck />} />
      <Route path="/" element={<RequireAuth>{p.home ?? <Home addSheet={(open, close) => <AddRecipeSheet open={open} onClose={close} />} />}</RequireAuth>} />
      <Route path="/record/*" element={<RequireAuth>{p.record ?? <RecordRoutes liveSlots={{ recorder: (sid, snap) => <RecorderSlot sessionId={sid} snap={snap} /> }} />}</RequireAuth>} />
      <Route path="/review/:sessionId" element={<RequireAuth>{p.review ?? <Review />}</RequireAuth>} />
      <Route path="/settings" element={<RequireAuth>{p.settings ?? <Settings />}</RequireAuth>} />
      <Route path="/settings/containers" element={<RequireAuth>{p.containers ?? <Containers />}</RequireAuth>} />
      <Route path="/camera-test" element={<RequireAuth>{p.cameraTest ?? <CameraTest />}</RequireAuth>} />
      <Route path="/debug/timers" element={<RequireAuth>{p.debugTimers ?? <DebugTimers />}</RequireAuth>} />
      <Route path="/profile" element={<RequireAuth>{p.profile ?? <Profile />}</RequireAuth>} />
      <Route path="*" element={<RequireAuth><Placeholder title="Not found" /></RequireAuth>} />
    </Routes>
  );
}

/** After each navigation, move focus to the new page's heading so screen readers announce it. */
function RouteFocus() {
  const { pathname } = useLocation();
  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    const t = setTimeout(() => {
      const main = document.querySelector("main");
      if (main && !main.id) main.id = "main";
      const h1 = main?.querySelector("h1") ?? document.querySelector("h1");
      if (h1 instanceof HTMLElement) {
        h1.tabIndex = -1;
        h1.focus({ preventScroll: true });
      }
    }, 60);
    return () => clearTimeout(t);
  }, [pathname]);
  return null;
}

export function App() {
  const load = useAuth((s) => s.load);
  useEffect(() => {
    void load();
  }, [load]);
  return (
    <ErrorBoundary>
      <BrowserRouter>
        <RouteFocus />
        <OfflineBanner />
        <AppRoutes />
        <Toasts />
      </BrowserRouter>
    </ErrorBoundary>
  );
}
