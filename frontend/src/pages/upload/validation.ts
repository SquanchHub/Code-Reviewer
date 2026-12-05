// Client-side prechecks for screen 3. The backend re-checks everything (B-3 limits, F9, F16);
// these only save a slow upload that would be refused anyway.

import { MAX_SPEC_BYTES, MAX_ZIP_BYTES } from "../../api/repos.ts";
import { formatBytes } from "../../components/format.ts";

const SPEC_EXTENSIONS = [".md", ".markdown", ".txt"];

function hasExtension(name: string, extensions: string[]): boolean {
  const lower = name.toLowerCase();
  return extensions.some((ext) => lower.endsWith(ext));
}

/** Starts with "PK\x03\x04", a zip local file header. An empty zip ("PK\x05\x06") has no files, so it fails too. */
async function looksLikeZip(file: File): Promise<boolean> {
  try {
    const head = new Uint8Array(await file.slice(0, 4).arrayBuffer());
    return head.length === 4 && head[0] === 0x50 && head[1] === 0x4b && head[2] === 0x03 && head[3] === 0x04;
  } catch {
    // Unreadable here (e.g. the file moved after it was picked): let the server decide.
    return true;
  }
}

/** Returns an error message, or null if the zip may be uploaded. */
export async function validateZip(file: File): Promise<string | null> {
  if (!hasExtension(file.name, [".zip"])) {
    return `“${file.name}” isn't a .zip file. Zip your repository folder and upload the .zip.`;
  }
  if (file.size === 0) return `“${file.name}” is empty.`;
  if (file.size > MAX_ZIP_BYTES) {
    return `“${file.name}” (${formatBytes(file.size)}) is over the 20 MB limit. Remove build output, virtual environments and data files, then zip it again.`;
  }
  if (!(await looksLikeZip(file))) {
    return `“${file.name}” isn't a valid zip archive (or it holds no files). Create it again with your system's “Compress” option.`;
  }
  return null;
}

/** Returns an error message, or null if the spec may be attached. */
export function validateSpec(file: File): string | null {
  if (!hasExtension(file.name, SPEC_EXTENSIONS)) {
    return `“${file.name}” isn't a text or Markdown file. Attach the spec as .md or .txt.`;
  }
  if (file.size === 0) return `“${file.name}” is empty.`;
  if (file.size > MAX_SPEC_BYTES) {
    return `“${file.name}” (${formatBytes(file.size)}) is over the 50 KB limit for a spec. Attach only the assignment text.`;
  }
  return null;
}
