import { useEffect, useState } from "react";

export type ThemeMode = "light" | "dark";

export const THEME_STORAGE_KEY = "shorttrace-theme";

function getSystemTheme(): ThemeMode {
  if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  return "light";
}

export function getSavedTheme(): ThemeMode | null {
  try {
    const saved = window.localStorage.getItem(THEME_STORAGE_KEY);
    if (saved === "light" || saved === "dark") {
      return saved;
    }
  } catch {
    // Storage unavailable (e.g. private browsing)
  }
  return null;
}

export function getEffectiveTheme(): ThemeMode {
  return getSavedTheme() ?? getSystemTheme();
}

export function applyTheme(mode: ThemeMode, persist: boolean): void {
  if (typeof document !== "undefined") {
    document.documentElement.dataset.theme = mode;
  }
  if (persist) {
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, mode);
    } catch {
      // Ignore storage write errors
    }
  }
}

export function useTheme(): { theme: ThemeMode; toggleTheme: () => void } {
  const [theme, setTheme] = useState<ThemeMode>(() => getEffectiveTheme());

  useEffect(() => {
    const saved = getSavedTheme();
    if (saved) {
      document.documentElement.dataset.theme = saved;
      setTheme(saved);
    }

    if (typeof window.matchMedia !== "function") {
      return;
    }
    const mql = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = (event: MediaQueryListEvent) => {
      if (!getSavedTheme()) {
        const next: ThemeMode = event.matches ? "dark" : "light";
        delete document.documentElement.dataset.theme;
        setTheme(next);
      }
    };
    if (typeof mql.addEventListener === "function") {
      mql.addEventListener("change", onChange);
      return () => mql.removeEventListener("change", onChange);
    }
  }, []);

  function toggleTheme() {
    const next: ThemeMode = theme === "dark" ? "light" : "dark";
    applyTheme(next, true);
    setTheme(next);
  }

  return { theme, toggleTheme };
}
