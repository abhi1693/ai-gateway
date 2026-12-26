// Targets and task rules can be blank or identical while editing. Keep their
// identity local to the form, including when an edit replaces the row object.
export function draftRows() {
  const ids = new WeakMap<object, number>();
  let next = 0;
  function key(row: object) {
    const id = ids.get(row);
    if (id !== undefined) return id;
    ids.set(row, ++next);
    return next;
  }
  function replace<T extends object>(row: T, updated: T) {
    ids.set(updated, key(row));
    return updated;
  }
  return { key, replace };
}
