export function clampSignalPage(page: number, pages: number): number {
  return Math.max(0, Math.min(page, Math.max(1, pages) - 1));
}
