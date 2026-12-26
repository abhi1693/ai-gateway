// Providers supply one script for the entire recording.
export function captionSource(script: string, duration: number) {
  const ms = Math.ceil(duration * 1000);
  const time = [
    Math.floor(ms / 3600000),
    Math.floor(ms / 60000) % 60,
    Math.floor(ms / 1000) % 60,
  ]
    .map((part) => String(part).padStart(2, "0"))
    .join(":");
  const end = time + "." + String(ms % 1000).padStart(3, "0");
  const text = script
    .trim()
    .replace(/\s+/g, " ")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
  return (
    "data:text/vtt;charset=utf-8," +
    encodeURIComponent(`WEBVTT\n\n00:00:00.000 --> ${end}\n${text}\n\n`)
  );
}
