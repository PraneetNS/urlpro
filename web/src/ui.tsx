import type { ReactNode } from "react";
import { useTheme } from "./theme";

export function ThemeToggle() {
  const { theme, toggleTheme } = useTheme();
  const isDark = theme === "dark";
  return (
    <button
      type="button"
      className="rcpt-theme-btn"
      onClick={toggleTheme}
      aria-pressed={isDark}
      aria-label={isDark ? "Switch to light mode" : "Switch to dark mode"}
      title={isDark ? "Switch to light paper" : "Switch to dark ink"}
    >
      {isDark ? "LIGHT" : "DARK"}
    </button>
  );
}

export type StampTone = "solid" | "tinted" | "dashed";

export function Stamp({
  children,
  tone = "tinted",
  className = "",
}: {
  children: ReactNode;
  tone?: StampTone;
  className?: string;
}) {
  const toneClass =
    tone === "solid"
      ? "rcpt-stamp-solid"
      : tone === "dashed"
        ? "rcpt-stamp-dashed"
        : "rcpt-stamp-tinted";
  return <span className={`rcpt-pill ${toneClass} ${className}`.trim()}>{children}</span>;
}

export function ReceiptHeader({
  brand = "ShortTrace",
  brandHref = "/",
  asHeading = false,
  right,
}: {
  brand?: string;
  brandHref?: string | null;
  asHeading?: boolean;
  right?: ReactNode;
}) {
  return (
    <header className="rcpt-header rcpt-header-bar">
      {asHeading ? (
        <h1 className="rcpt-brand">{brand}</h1>
      ) : brandHref ? (
        <a href={brandHref} className="rcpt-brand">
          {brand}
        </a>
      ) : (
        <span className="rcpt-brand">{brand}</span>
      )}
      <div className="rcpt-header-right">
        {right}
        <ThemeToggle />
      </div>
    </header>
  );
}
