import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import Sidebar from "../components/Sidebar";
import type { LibraryInfo } from "../api/types";

const info = {
  total: 10,
  estados: [],
  idiomas: [],
  tags: [
    { value: "Adventure", count: 7 },
    { value: "Big Breast Heroine", count: 5 },
    { value: "Fantasy", count: 4 },
    { value: "favorito", count: 2 },
    { value: "Fanmade", count: 1 },
  ],
} as unknown as LibraryInfo;

function setup(onTag = vi.fn()) {
  render(<Sidebar info={info} estado="" idioma="" tag="" open onEstado={vi.fn()} onIdioma={vi.fn()} onTag={onTag} onAll={vi.fn()} onClose={vi.fn()} />);
  const section = screen.getByRole("region", { name: "Etiquetas" });
  const labels = () => within(section).queryAllByRole("button").map((b) => b.querySelector(".side-label")!.textContent);
  const search = (v: string) => fireEvent.change(screen.getByLabelText("Buscar etiqueta"), { target: { value: v } });
  return { labels, search };
}

describe("Sidebar tag search", () => {
  it("pins the favorite tag first, once, and filters the rest partially and case-insensitively", () => {
    const { labels, search } = setup();
    expect(labels()).toEqual(["favorito", "Adventure", "Big Breast Heroine", "Fantasy", "Fanmade"]);
    search("FAN");
    expect(labels()).toEqual(["favorito", "Fantasy", "Fanmade"]);
    search("fav"); // matches the favorite only: still shown once
    expect(labels()).toEqual(["favorito"]);
  });

  it("ignores extra spaces, shows an empty state and clears with Escape", () => {
    const { labels, search } = setup();
    search("  big   breast ");
    expect(labels()).toEqual(["favorito", "Big Breast Heroine"]);
    search("zzz");
    expect(labels()).toEqual(["favorito"]);
    expect(screen.getByText("Ninguna etiqueta coincide con «zzz».")).toBeTruthy();
    fireEvent.keyDown(screen.getByLabelText("Buscar etiqueta"), { key: "Escape" });
    expect(labels()).toHaveLength(5);
  });

  it("the pinned favorite still filters like any other tag", () => {
    const onTag = vi.fn();
    setup(onTag);
    fireEvent.click(screen.getByRole("button", { name: /favorito/ }));
    expect(onTag).toHaveBeenCalledWith("favorito");
  });
});
