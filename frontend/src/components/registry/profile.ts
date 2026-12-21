export function durations(values: number[]) {
  return values.length > 3 && values.every((v, i) => v === values[0] + i)
    ? values[0] + "–" + values.at(-1) + " seconds"
    : values.join(", ") + " seconds";
}
