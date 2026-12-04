import { useParams } from "react-router-dom";

import Card from "../components/Card.tsx";
import RepoStatusView from "./upload/RepoStatusView.tsx";
import UploadForm from "./upload/UploadForm.tsx";

// Screen 3 (docs/mockups/03-upload-codemap.html). /upload shows the form; /repos/:repoId shows
// that repo's processing status, scrub report and features.
export default function UploadGraph() {
  const { repoId } = useParams();
  if (repoId === undefined) return <UploadForm />;

  const id = Number(repoId);
  if (!Number.isInteger(id) || id <= 0) {
    return (
      <Card role="alert" title="Repository not found">
        <p className="muted">“{repoId}” isn't a repository link.</p>
      </Card>
    );
  }
  // Keyed so moving between repos starts from a clean state (no previous repo's data or timers).
  return <RepoStatusView key={id} repoId={id} />;
}
