// hooks/useNarrow.ts
//
// The narrow-screen flag (a phone gets the short placeholder), moved out of App.tsx unchanged (the 400-line cap).

import { useEffect, useState } from "react";
import { wide } from "../appShared";

export function useNarrow(): boolean {
  const [narrow, setNarrow] = useState(() => !wide(520));
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia("(min-width: 520px)");
    const on = () => setNarrow(!mq.matches);
    mq.addEventListener?.("change", on);
    return () => mq.removeEventListener?.("change", on);
  }, []);
  return narrow;
}
