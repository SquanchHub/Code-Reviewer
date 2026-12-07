// Calls behind screens 2, 3 and 5 (My repositories, Upload & Feature Graph, Readiness). Pages import these
// instead of building paths, so a shape change from §4.4 is fixed here and in types.ts only.

import { api, apiFetch, apiUpload, type UploadOptions } from "./client.ts";
import type { FeatureGraph, FeatureSummary, RepoCreated, RepoDetail, RepoSummary } from "./types.ts";

/** Spec limit on the uploaded zip (POST /repos, B-3 checks it again while streaming). */
export const MAX_ZIP_BYTES = 20 * 1024 * 1024;
/** Spec limit on the assignment spec text (POST /repos/{id}/spec, B-6). */
export const MAX_SPEC_BYTES = 50 * 1024;

/** GET /api/repos: the signed-in student's repos, with status and band counts. */
export function listRepos(): Promise<RepoSummary[]> {
  return api.get<RepoSummary[]>("/repos");
}

/** POST /api/repos (multipart: course_id, file) → 202 {id, status: "queued"}. */
export function uploadRepo(courseId: number, zip: File, options?: UploadOptions): Promise<RepoCreated> {
  const form = new FormData();
  form.append("course_id", String(courseId));
  form.append("file", zip, zip.name);
  return apiUpload<RepoCreated>("/repos", form, options);
}

/**
 * POST /api/repos/{id}/spec: attach or replace the assignment spec.
 * §4.4 doesn't fix the body yet; this sends it like the zip (multipart `file`) until B-6 lands.
 */
export function attachSpec(repoId: number, spec: File): Promise<unknown> {
  const form = new FormData();
  form.append("file", spec, spec.name);
  return apiUpload<unknown>(`/repos/${repoId}/spec`, form);
}

/** GET /api/repos/{id}: status, scrub report (counts only) and parse errors. */
export function getRepo(repoId: number, signal?: AbortSignal): Promise<RepoDetail> {
  return apiFetch<RepoDetail>(`/repos/${repoId}`, { signal });
}

/** GET /api/repos/{id}/features. */
export function listFeatures(repoId: number, signal?: AbortSignal): Promise<FeatureSummary[]> {
  return apiFetch<FeatureSummary[]>(`/repos/${repoId}/features`, { signal });
}

/** GET /api/repos/{id}/features/{fid}/graph: one feature's nodes and call edges. */
export function getFeatureGraph(repoId: number, featureId: number, signal?: AbortSignal): Promise<FeatureGraph> {
  return apiFetch<FeatureGraph>(`/repos/${repoId}/features/${featureId}/graph`, { signal });
}
