import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";

import { type ApiError, toApiError } from "../../api/client.ts";
import { attachSpec, uploadRepo } from "../../api/repos.ts";
import type { MeCourse } from "../../api/types.ts";
import { useAuth } from "../../auth/context.ts";
import Card from "../../components/Card.tsx";
import FileDrop from "../../components/FileDrop.tsx";
import { formatBytes } from "../../components/format.ts";
import { validateSpec, validateZip } from "./validation.ts";

// Screen 3, upload half (docs/mockups/03-upload-codemap.html): course, zip, optional spec.
// POST /repos, then POST /repos/{id}/spec if a spec is attached, then on to /repos/{id}.

type Phase =
  | { kind: "idle" }
  | { kind: "uploading"; loaded: number; total: number }
  | { kind: "attaching"; repoId: number }
  // The repo exists; only the spec failed. The zip part of the form stays locked.
  | { kind: "specFailed"; repoId: number; error: ApiError }
  | { kind: "error"; error: ApiError };

/**
 * Zips uploaded in this tab: "course:name:size:lastModified" → repo id. Picking the same file for
 * the same course again asks for confirmation, so a back-button or second click can't silently
 * queue a duplicate repo.
 */
const recentUploads = new Map<string, number>();

function signature(courseId: number, file: File): string {
  return `${courseId}:${file.name}:${file.size}:${file.lastModified}`;
}

export default function UploadForm() {
  const auth = useAuth();
  const courses = auth.status === "authenticated" ? auth.user.courses.filter((c) => c.course_role === "student") : [];

  if (courses.length === 0) {
    return (
      <>
        <h1 className="page-title">Upload a repository</h1>
        <Card title="You're not enrolled in a course yet">
          <p className="muted">
            Repositories belong to a course. Ask your instructor or an admin to enroll you as a student, then come
            back here to upload.
          </p>
        </Card>
      </>
    );
  }
  return <UploadFormInner courses={courses} />;
}

function UploadFormInner({ courses }: { courses: MeCourse[] }) {
  const navigate = useNavigate();
  const ids = { course: useId(), zip: useId(), zipError: useId(), spec: useId(), specError: useId(), busyNote: useId() };

  const [courseId, setCourseId] = useState(courses.length === 1 ? String(courses[0]?.id) : "");
  const [courseError, setCourseError] = useState<string | null>(null);
  const [zip, setZip] = useState<File | null>(null);
  const [zipError, setZipError] = useState<string | null>(null);
  const [checkingZip, setCheckingZip] = useState(false);
  const [spec, setSpec] = useState<File | null>(null);
  const [specError, setSpecError] = useState<string | null>(null);
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const [duplicateOf, setDuplicateOf] = useState<number | null>(null);

  // Set synchronously on submit, so a double click or Enter+click can't send two uploads.
  const submitting = useRef(false);
  const zipCheck = useRef(0);
  const abort = useRef<AbortController | null>(null);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      abort.current?.abort();
    };
  }, []);

  const busy = phase.kind === "uploading" || phase.kind === "attaching";
  const zipLocked = busy || phase.kind === "specFailed";

  // Closing or reloading the tab mid-upload asks first: the server may already have the zip, and
  // the student would not see where it went. (Cancel is disabled meanwhile; see the button row.)
  useEffect(() => {
    if (!busy) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [busy]);

  const pickZip = (file: File | null) => {
    const check = ++zipCheck.current;
    setZip(file);
    setZipError(null);
    setDuplicateOf(null);
    if (phase.kind === "error") setPhase({ kind: "idle" });
    if (!file) {
      setCheckingZip(false);
      return;
    }
    setCheckingZip(true);
    void validateZip(file).then((message) => {
      // A newer pick replaced this file while its header was being read.
      if (check !== zipCheck.current || !mounted.current) return;
      setZipError(message);
      setCheckingZip(false);
    });
  };

  const pickSpec = (file: File | null) => {
    setSpec(file);
    setSpecError(file ? validateSpec(file) : null);
  };

  const finish = (repoId: number) => navigate(`/repos/${repoId}`);

  const sendSpec = async (repoId: number, file: File) => {
    setPhase({ kind: "attaching", repoId });
    try {
      await attachSpec(repoId, file);
    } catch (err) {
      if (mounted.current) setPhase({ kind: "specFailed", repoId, error: toApiError(err) });
      return;
    }
    if (mounted.current) finish(repoId);
  };

  const onSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (submitting.current || checkingZip) return;

    const course = Number(courseId);
    const noCourse = !courseId ? "Choose the course this repository is for." : null;
    const noZip = !zip ? "Choose a .zip of your repository." : null;
    setCourseError(noCourse);
    if (noZip) setZipError(noZip);
    if (noCourse || noZip || zipError || specError || !zip) {
      // Move focus to the first problem so keyboard and screen-reader users land on it.
      document.getElementById(noCourse ? ids.course : noZip || zipError ? ids.zip : ids.spec)?.focus();
      return;
    }

    const sig = signature(course, zip);
    const earlier = recentUploads.get(sig);
    if (earlier !== undefined && duplicateOf === null) {
      setDuplicateOf(earlier);
      return;
    }

    submitting.current = true;
    setDuplicateOf(null);
    setPhase({ kind: "uploading", loaded: 0, total: zip.size });
    const controller = new AbortController();
    abort.current = controller;
    let repoId: number;
    try {
      const created = await uploadRepo(course, zip, {
        signal: controller.signal,
        onProgress: ({ loaded, total }) => {
          if (mounted.current) setPhase({ kind: "uploading", loaded, total });
        },
      });
      repoId = created.id;
    } catch (err) {
      submitting.current = false;
      if (mounted.current) setPhase({ kind: "error", error: toApiError(err) });
      return;
    } finally {
      abort.current = null;
    }
    recentUploads.set(sig, repoId);
    if (!mounted.current) return;
    if (spec) await sendSpec(repoId, spec);
    else finish(repoId);
  };

  const selectedCourse = courses.find((c) => String(c.id) === courseId);

  return (
    <>
      <h1>Upload a repository</h1>
      <p className="muted page-title">
        Viva scrubs secrets in code before anything is stored or sent to the model, then maps your features as call
        graphs.
      </p>

      <p className="sr-only" role="status" aria-live="polite">
        {phase.kind === "uploading" && "Uploading your repository."}
        {phase.kind === "attaching" && "Repository uploaded. Attaching the assignment spec."}
      </p>

      <Card>
        <form noValidate onSubmit={(event) => void onSubmit(event)} aria-busy={busy}>
          <label htmlFor={ids.course} className="field-label">
            Course
          </label>
          <select
            id={ids.course}
            className="course-select"
            value={courseId}
            disabled={zipLocked}
            aria-invalid={courseError ? true : undefined}
            aria-describedby={courseError ? `${ids.course}-error` : undefined}
            onChange={(event) => {
              setCourseId(event.target.value);
              setCourseError(null);
              setDuplicateOf(null);
            }}
          >
            {courses.length > 1 && <option value="">Choose a course…</option>}
            {courses.map((c) => (
              <option key={c.id} value={c.id}>
                {c.code} · {c.term}
                {c.name ? ` — ${c.name}` : ""}
              </option>
            ))}
          </select>
          {courseError && (
            <p id={`${ids.course}-error`} className="field-error">
              {courseError}
            </p>
          )}

          <FileDrop
            id={ids.zip}
            label={<b>Drop your repository .zip here</b>}
            hint="or click to browse · max 20 MB, Python"
            accept=".zip,application/zip,application/x-zip-compressed"
            file={zip}
            onFile={pickZip}
            disabled={zipLocked}
            invalid={zipError !== null}
            errorId={zipError ? ids.zipError : undefined}
          />
          {checkingZip && <p className="muted field-note">Checking the file…</p>}
          {zipError && (
            <p id={ids.zipError} className="field-error" role="alert">
              {zipError}
            </p>
          )}

          <FileDrop
            id={ids.spec}
            compact
            label="Optional: attach the assignment spec (.md or .txt) so questions match what was asked"
            hint="max 50 KB"
            accept=".md,.markdown,.txt,text/markdown,text/plain"
            file={spec}
            onFile={pickSpec}
            disabled={busy}
            invalid={specError !== null}
            errorId={specError ? ids.specError : undefined}
          />
          {specError && (
            <p id={ids.specError} className="field-error" role="alert">
              {specError}
            </p>
          )}

          {duplicateOf !== null && (
            <div className="stale-warning" role="alert">
              You already uploaded this zip to {selectedCourse ? selectedCourse.code : "this course"} in this tab.{" "}
              <Link to={`/repos/${duplicateOf}`}>Open that upload</Link>, or press “Upload again” to queue a second copy.
            </div>
          )}

          {phase.kind === "uploading" && <UploadProgress loaded={phase.loaded} total={phase.total} />}
          {phase.kind === "attaching" && (
            <p className="muted upload-progress" role="status">
              Repository uploaded. Attaching the assignment spec…
            </p>
          )}

          {phase.kind === "error" && <UploadError error={phase.error} />}

          {phase.kind === "specFailed" ? (
            <div className="upload-error" role="alert">
              <p>
                <b>Your repository was uploaded, but the assignment spec wasn't attached.</b> {phase.error.detail}
              </p>
              <p className="muted">
                Viva has already started processing the repository, and questions may be generated before a spec
                attached now arrives. A late spec may not change those questions. They are still grounded in your
                code. You can fix the spec above and try again, or carry on without it.
              </p>
              <div className="button-row">
                <button
                  type="button"
                  className="btn"
                  disabled={!spec || specError !== null}
                  onClick={() => spec && void sendSpec(phase.repoId, spec)}
                >
                  Try attaching again
                </button>
                <button type="button" className="btn ghost" onClick={() => finish(phase.repoId)}>
                  Continue without the spec
                </button>
              </div>
            </div>
          ) : (
            <div className="button-row">
              <button type="submit" className="btn" disabled={busy || checkingZip}>
                {busy ? "Uploading…" : duplicateOf !== null ? "Upload again" : "Upload and scrub"}
              </button>
              {busy ? (
                // A link here would unmount the form and abort the request, but the server may already
                // have created the repo, leaving the student with an upload they think they cancelled.
                <button type="button" className="btn ghost" disabled aria-describedby={ids.busyNote}>
                  Cancel
                </button>
              ) : (
                <Link className="btn ghost" to="/repos">
                  Cancel
                </Link>
              )}
            </div>
          )}
          {busy && (
            <p id={ids.busyNote} className="muted field-note">
              Keep this page open until the upload finishes. It can't be cancelled once it has started.
            </p>
          )}
        </form>
      </Card>
    </>
  );
}

function UploadProgress({ loaded, total }: { loaded: number; total: number }) {
  const sent = total > 0 && loaded >= total;
  return (
    <div className="upload-progress">
      <progress max={total || 1} value={loaded} aria-label="Upload progress" />
      <p className="muted">
        {sent
          ? "Upload sent. Waiting for Viva to queue it…"
          : `Uploading: ${formatBytes(loaded)} of ${formatBytes(total)}. Keep this page open.`}
      </p>
    </div>
  );
}

function UploadError({ error }: { error: ApiError }) {
  return (
    <div className="upload-error" role="alert">
      <p>
        <b>The upload didn't go through.</b> {uploadFailureText(error)}
      </p>
      <p className="muted error-detail">
        {error.detail} <code>({error.code})</code>
      </p>
    </div>
  );
}

function uploadFailureText(error: ApiError): string {
  if (error.code === "timeout") {
    return "The upload stopped making progress, so Viva gave up waiting. Check My repos first: if the upload is listed there, it was received and you don't need to send it again.";
  }
  if (error.code === "network_error") {
    return "Viva couldn't reach the server. Check My repos first: if the upload is listed there, it was received and you don't need to send it again.";
  }
  if (error.status === 413) return "The zip is over the size limit.";
  if (error.status === 403) return "You can only upload to a course you're enrolled in as a student.";
  if (error.status === 400 || error.status === 422) return "Viva refused this zip. Fix the problem below and try again.";
  return "Something went wrong on our side. Try again in a moment.";
}
