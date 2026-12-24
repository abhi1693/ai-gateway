import { Dialog } from "@/ui/organisms/dialog";
import { useEffect, useState, type ReactNode } from "react";

export function Frame({
  children,
  close,
}: Readonly<{
  children: ReactNode;
  close: () => void;
}>) {
  const [small, setSmall] = useState(
    () => matchMedia("(max-width: 1100px)").matches,
  );

  useEffect(() => {
    const media = matchMedia("(max-width: 1100px)");
    function changed() {
      setSmall(media.matches);
    }
    media.addEventListener("change", changed);
    return () => media.removeEventListener("change", changed);
  }, []);
  if (small)
    return (
      <Dialog
        label="Playground inspector"
        className="pg-inspector pg-sheet"
        onDismiss={close}
      >
        {children}
      </Dialog>
    );
  return (
    <section className="pg-inspector" aria-label="Playground inspector">
      {children}
    </section>
  );
}
