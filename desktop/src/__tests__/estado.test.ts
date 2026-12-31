import { describe, expect, it } from "vitest";
import { estadoClass } from "../lib/estado";

describe("estadoClass", () => {
  it("maps Buggeado to its own badge", () => {
    expect(estadoClass("Buggeado")).toBe("badge badge-bugged");
    expect(estadoClass(" buggeado ")).toBe("badge badge-bugged");
  });
  it("keeps existing states", () => {
    expect(estadoClass("Terminado")).toBe("badge badge-done");
    expect(estadoClass("Raro")).toBe("badge badge-other");
  });
});
