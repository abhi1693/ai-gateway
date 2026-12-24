// A negative index means focus is still in the search field.
export function nextOption(
  count: number,
  index: number,
  direction: 1 | -1,
  disabled?: (index: number) => boolean,
) {
  const start = index < 0 && direction < 0 ? 0 : index;
  for (let step = 1; step <= count; step++) {
    const next = (start + step * direction + count) % count;
    if (!disabled?.(next)) return next;
  }
  return -1;
}

export function comboAction(key: string, open: boolean, searching: boolean) {
  switch (key) {
    case "Escape":
      return open ? "dismiss" : null;
    case "Tab":
      return open ? "leave" : null;
    case "Enter":
      return open ? "select" : "open";
    case "ArrowDown":
      return "next";
    case "ArrowUp":
      return "previous";
    // Preserve native text editing while a search is in progress.
    case "Home":
      return open && !searching ? "first" : null;
    case "End":
      return open && !searching ? "last" : null;
    default:
      return null;
  }
}
