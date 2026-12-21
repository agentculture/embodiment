// hooks/useTheme.ts
//
// The colour theme state and its toggle, moved out of App.tsx unchanged (the 400-line cap).

import { useLayoutEffect, useState } from "react";
import { loadTheme, type Theme } from "../appShared";

export function useTheme() {
  const [theme, setTheme] = useState<Theme>(loadTheme);
  // A layout effect: the root has the new theme before any child's effect draws in its colours
  // (the still strip reads the theme's colours when it redraws).
  useLayoutEffect(() => {
    const root = document.documentElement;
    if (theme) root.setAttribute("data-theme", theme);
    else root.removeAttribute("data-theme");
  }, [theme]);
  const toggleTheme = () => {
    const dark = theme ? theme === "dark" : window.matchMedia?.("(prefers-color-scheme: dark)").matches;
    const next: Theme = dark ? "light" : "dark";
    setTheme(next);
    try {
      window.localStorage.setItem("gwen-theme", next);
    } catch {
      // a blocked store only loses the remembered theme
    }
  };
  return { theme, toggleTheme };
}
