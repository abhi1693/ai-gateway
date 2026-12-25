export function dimensions(value: string) {
  if (value.includes(":")) return "Aspect ratio · " + value;
  const [width, height] = value.split("x").map(Number);
  let shape = "Square";
  if (width !== height) shape = width > height ? "Landscape" : "Portrait";
  return `${shape} · ${width} × ${height}`;
}

export function sizeFieldLabel(sizes: string[], aspectRatio?: string) {
  if (!sizes.length) return aspectRatio ? "Image aspect ratio" : "Image size";
  if (sizes.every((s) => s.includes(":"))) return "Image aspect ratio";
  return sizes.some((s) => s.includes(":"))
    ? "Image size or aspect ratio"
    : "Image size";
}

export function sizeOption(value: string) {
  if (!value) return {};
  return value.includes(":") ? { aspect_ratio: value } : { size: value };
}
