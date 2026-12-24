export function tidy(value: string) {
  const point = value.lastIndexOf(".");
  if (point < 0 || /\D/.test(value.slice(point + 1))) return value;
  let end = value.length;
  while (value[end - 1] === "0") end--;
  return value.slice(0, end === point + 1 ? point : end);
}
