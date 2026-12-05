// Calls behind screen 2 (My repositories). Pages import these instead of building paths,
// so a shape change from §4.4 is fixed here and in types.ts only.

import { api } from "./client.ts";
import type { RepoSummary } from "./types.ts";

/** GET /api/repos: the signed-in student's repos, with status and band counts. */
export function listRepos(): Promise<RepoSummary[]> {
  return api.get<RepoSummary[]>("/repos");
}
