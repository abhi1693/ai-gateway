import scout from "../wardn-ai.svg";

// Next exports image metadata; the standalone controls gallery inlines the SVG.
export const scoutUrl: string = typeof scout === "string" ? scout : scout.src;

export function BrandMark({ className }: Readonly<{ className?: string }>) {
  return (
    <img className={className} src={scoutUrl} alt="" width={38} height={38} />
  );
}

export function Brand() {
  return (
    <div className="brand">
      <BrandMark />
      AI Gateway
    </div>
  );
}
