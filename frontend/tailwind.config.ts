import type { Config } from "tailwindcss";

// Colours come from CSS variables in src/theme/tokens.css (DESIGN.md section 10), so a new brand only changes the variables.
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        brand: { 50: "var(--brand-50)", 100: "var(--brand-100)", 200: "var(--brand-200)", 300: "var(--brand-300)", 400: "var(--brand-400)",
                 500: "var(--brand-500)", 600: "var(--brand-600)", 700: "var(--brand-700)", 800: "var(--brand-800)", 900: "var(--brand-900)" },
        ink: { DEFAULT: "var(--ink)", soft: "var(--ink-soft)", muted: "var(--ink-muted)" },
        line: { DEFAULT: "var(--line)", strong: "var(--line-strong)" },
        surface: { DEFAULT: "var(--surface)", alt: "var(--surface-alt)", sunken: "var(--surface-sunken)" },
        ok: { DEFAULT: "var(--ok)", bg: "var(--ok-bg)" },
        warn: { DEFAULT: "var(--warn)", bg: "var(--warn-bg)" },
        bad: { DEFAULT: "var(--bad)", bg: "var(--bad-bg)" },
        info: { DEFAULT: "var(--info)", bg: "var(--info-bg)" },
        slate: { header: "var(--slate-header)" },
      },
      fontFamily: {
        sans: ["Inter", "system-ui", "Segoe UI", "Roboto", "sans-serif"],
        display: ["Space Grotesk", "Inter", "system-ui", "sans-serif"],
        mono: ["ui-monospace", "SFMono-Regular", "Menlo", "monospace"],
      },
      borderRadius: { xl: "0.75rem" },
      boxShadow: { card: "0 1px 2px rgba(16,24,40,.05), 0 1px 3px rgba(16,24,40,.06)", pop: "0 8px 24px rgba(16,24,40,.14)" },
      width: { sidebar: "256px" },
    },
  },
  plugins: [],
} satisfies Config;
