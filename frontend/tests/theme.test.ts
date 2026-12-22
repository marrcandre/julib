import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { initialTheme, applyTheme } from "../src/theme";
describe("theme", () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => vi.unstubAllGlobals());
  it("resolves the operating system preference to a concrete initial theme", () => {
    vi.stubGlobal("matchMedia", vi.fn().mockReturnValue({ matches: true }));
    expect(initialTheme()).toBe("light");
    vi.stubGlobal("matchMedia", vi.fn().mockReturnValue({ matches: false }));
    expect(initialTheme()).toBe("dark");
  });
  it("restores only saved light or dark preferences", () => {
    vi.stubGlobal("matchMedia", vi.fn().mockReturnValue({ matches: false }));
    localStorage.setItem("julib-theme", "light");
    expect(initialTheme()).toBe("light");
    localStorage.setItem("julib-theme", "system");
    expect(initialTheme()).toBe("dark");
  });
  it("persists manual preference", () => {
    applyTheme("dark");
    expect(document.documentElement.classList.contains("dark")).toBe(true);
    expect(localStorage.getItem("julib-theme")).toBe("dark");
  });
});
