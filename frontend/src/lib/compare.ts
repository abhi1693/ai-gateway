// Keep identifier ordering consistent across browser and server locales.
export function compareIdentifiers(left: string, right: string): number {
  if (left === right) return 0;
  return left < right ? -1 : 1;
}
