import { Navigate, Route, Routes } from "react-router-dom";

import AdminConsole from "./pages/AdminConsole.tsx";
import InstructorView from "./pages/InstructorView.tsx";
import MockReview from "./pages/MockReview.tsx";
import ReadinessReport from "./pages/ReadinessReport.tsx";
import Repos from "./pages/Repos.tsx";
import SignIn from "./pages/SignIn.tsx";
import UploadGraph from "./pages/UploadGraph.tsx";

// One route per screen in docs/spec.md "Screens".
export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<SignIn />} />
      <Route path="/repos" element={<Repos />} />
      <Route path="/upload" element={<UploadGraph />} />
      <Route path="/sessions/:sessionId" element={<MockReview />} />
      <Route path="/repos/:repoId/report" element={<ReadinessReport />} />
      <Route path="/instructor" element={<InstructorView />} />
      <Route path="/admin" element={<AdminConsole />} />
      <Route path="*" element={<Navigate to="/login" replace />} />
    </Routes>
  );
}
