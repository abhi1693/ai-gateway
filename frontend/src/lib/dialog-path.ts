import { useEffect, useState } from "react";
import { localPage, scopedHref } from "./navigation";

// These editors share their list's static export. A direct link has no list
// entry to return to, so closing it replaces the URL instead of leaving the app.
export function useDialogPath(list: string) {
  const [path, setPath] = useState(list);
  useEffect(() => {
    const sync = () => setPath(localPage());
    sync();
    window.addEventListener("popstate", sync);
    return () => window.removeEventListener("popstate", sync);
  }, []);
  function open(next: string) {
    history.pushState({ dialogList: scopedHref(list) }, "", scopedHref(next));
    setPath(next);
  }
  function close() {
    if (history.state?.dialogList === scopedHref(list)) {
      history.back();
    } else {
      history.replaceState(null, "", scopedHref(list));
      setPath(list);
    }
  }
  return { path, open, close };
}
