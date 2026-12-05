/** "812 B", "48.2 KB", "19.6 MB" (binary units, matching the 20 MB = 20 × 1024 × 1024 limit). */
export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
