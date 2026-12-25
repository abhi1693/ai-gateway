export const time = (value: number) => new Date(value * 1000).toLocaleString();

export const number = (value: number | null) =>
  value == null
    ? "—"
    : value.toLocaleString(undefined, { maximumFractionDigits: 2 });

export const ms = (value: number | null) =>
  value == null ? "—" : number(value) + " ms";
