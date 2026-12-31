import { describe, it, expect, beforeEach } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { applyTheme, loadTheme, saveTheme, THEMES } from "../lib/theme";
import { useTheme } from "../hooks/useTheme";
import css from "../styles.css?raw";

const NEW_THEMES = THEMES.map((t) => t.value).filter((v) => !["system", "light", "dark", "night"].includes(v));
const rules = [...css.replace(/\/\*[\s\S]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, sel, body]) => ({
  sels: sel.split(",").map((s) => s.trim()),
  vars: Object.fromEntries([...body.matchAll(/(--[\w-]+):\s*([^;]+)/g)].map((m) => [m[1], m[2].trim()])),
}));
/** Base :root (first block only) plus every rule naming the theme, with plain var(--x) resolved. */
function tokens(theme: string) {
  const own = rules.filter((r) => r.sels.includes(`:root[data-theme="${theme}"]`));
  const all: Record<string, string> = Object.assign({}, rules.find((r) => r.sels.includes(":root"))!.vars, ...own.map((r) => r.vars));
  const get = (k: string): string => {
    const ref = all[k]?.match(/^var\((--[\w-]+)\)$/);
    return ref ? get(ref[1]) : all[k];
  };
  return get;
}
function luminance(hex: string) {
  if (!/^#([0-9a-f]{3}|[0-9a-f]{6})$/i.test(hex)) throw new Error(`not a hex colour: ${hex}`);
  const full = hex.length === 4 ? hex.replace(/[0-9a-f]/gi, "$&$&") : hex;
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(full.slice(i, i + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
function contrast(a: string, b: string) {
  const [lo, hi] = [luminance(a), luminance(b)].sort((x, y) => x - y);
  return (hi + 0.05) / (lo + 0.05);
}
const STATES = ["todo", "doing", "done", "bugged", "err", "warn"];

describe("theme", () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.removeAttribute("data-theme");
  });

  it("defaults to system and ignores invalid stored values", () => {
    expect(loadTheme()).toBe("system");
    localStorage.setItem("rpglib.theme", "neon");
    expect(loadTheme()).toBe("system");
  });

  it("saves and applies the theme; system removes the attribute", () => {
    saveTheme("night");
    expect(localStorage.getItem("rpglib.theme")).toBe("night");
    expect(loadTheme()).toBe("night");
    applyTheme("night");
    expect(document.documentElement.getAttribute("data-theme")).toBe("night");
    applyTheme("system");
    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
  });

  it("loads and applies every theme", () => {
    for (const { value } of THEMES) {
      saveTheme(value);
      expect(loadTheme()).toBe(value);
      applyTheme(value);
      expect(document.documentElement.getAttribute("data-theme")).toBe(value === "system" ? null : value);
    }
  });

  it.each(NEW_THEMES)("%s keeps WCAG AA contrast and the dark state colours", (theme) => {
    const get = tokens(theme);
    const pairs = [
      ...["--text", "--muted"].flatMap((fg) => ["--bg", "--surface", "--surface-2"].map((bg) => [fg, bg])),
      ["--accent-text", "--accent"], ["--accent-hover-text", "--accent-hover"],
      ["--danger", "--surface-2"], ["--danger-text", "--danger"],
      ...STATES.map((s) => [`--${s}-fg`, `--${s}-bg`]),
    ];
    for (const [fg, bg] of pairs) expect(contrast(get(fg), get(bg)), `${fg} on ${bg}`).toBeGreaterThanOrEqual(4.5);
    const dark = tokens("dark");
    for (const k of STATES.flatMap((s) => [`--${s}-bg`, `--${s}-fg`])) expect(get(k), k).toBe(dark(k));
  });

  it("useTheme persists changes and restores them", () => {
    const { result } = renderHook(() => useTheme());
    act(() => result.current[1]("dark"));
    expect(localStorage.getItem("rpglib.theme")).toBe("dark");
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
    const again = renderHook(() => useTheme());
    expect(again.result.current[0]).toBe("dark");
  });
});
