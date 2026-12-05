import { Route, Routes } from "react-router-dom";

import { HomeRedirect, RequireAuth, RequireRole } from "./auth/guards.tsx";
import AppLayout from "./components/AppLayout.tsx";
import AdminConsole from "./pages/AdminConsole.tsx";
import InstructorView from "./pages/InstructorView.tsx";
import MockReview from "./pages/MockReview.tsx";
import PracticeSetup from "./pages/PracticeSetup.tsx";
import ReadinessReport from "./pages/ReadinessReport.tsx";
import Repos from "./pages/Repos.tsx";
import SignIn from "./pages/SignIn.tsx";
import UploadGraph from "./pages/UploadGraph.tsx";

// One route per screen in docs/spec.md "Screens". /login stays outside the signed-in layout
// (screen 1 is Vincent's, V-3); every other screen requires GET /me and the matching role.
export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<SignIn />} />
      <Route element={<RequireAuth />}>
        <Route element={<AppLayout />}>
          <Route element={<RequireRole role="student" />}>
            <Route path="/repos" element={<Repos />} />
            <Route path="/upload" element={<UploadGraph />} />
            <Route path="/repos/:repoId" element={<UploadGraph />} />
            <Route path="/repos/:repoId/practice" element={<PracticeSetup />} />
            <Route path="/sessions/:sessionId" element={<MockReview />} />
            <Route path="/repos/:repoId/report" element={<ReadinessReport />} />
          </Route>
          <Route element={<RequireRole role="instructor" />}>
            <Route path="/instructor" element={<InstructorView />} />
          </Route>
          <Route element={<RequireRole role="admin" />}>
            <Route path="/admin" element={<AdminConsole />} />
          </Route>
        </Route>
      </Route>
      <Route path="*" element={<HomeRedirect />} />
    </Routes>
  );
}
