import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { invoke } from "@tauri-apps/api/core";
import OtomiDialog from "../components/OtomiDialog";
import type { OtomiRow } from "../api/types";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(), Channel: class { onmessage: unknown } }));
vi.mock("@tauri-apps/plugin-dialog", () => ({ open: vi.fn() }));
const mockInvoke = vi.mocked(invoke);

const scan = {
  items: [
    { code: "AAAAAA", paths: ["C:/x/a"], existing: null },
    { code: "BBBBBB", paths: ["C:/x/b", "C:/y/b"], existing: null },
    { code: "CCCCCC", paths: ["C:/x/c"], existing: "id 4" },
  ],
  invalid: ["C:/x/otomi-games.com_mal!"],
  scanned: 10,
  cancelled: false,
  truncated: false,
};
const row = (code: string, over: Partial<OtomiRow> = {}): OtomiRow => ({
  code, estado: "encontrado", titulo: "Título " + code, rj: "RJ1", codigo: "RJ1", url: "https://otomi-games.com/" + code,
  hasCover: false, avisos: [], duplicadoPor: null, confirmar: [], error: null, ...over,
});

function setup(rows: OtomiRow[]) {
  mockInvoke.mockImplementation(async (cmd: string, args?: unknown) => {
    if (cmd === "otomi_scan") return scan;
    if (cmd === "otomi_lookup") return rows;
    if (cmd === "otomi_preview") return { ...rows.find((r) => r.code === (args as { code: string }).code), descripcion: "Línea 1\nLínea 2", coverDataUrl: null, slug: "s", paths: [] };
    if (cmd === "otomi_add") return (args as { codes: string[] }).codes.map((code) => ({ code, ok: true, gameId: 1, error: null }));
    throw new Error("unexpected " + cmd);
  });
}
async function run(rows: OtomiRow[], onAdded = vi.fn()) {
  setup(rows);
  render(<OtomiDialog readOnly={false} onClose={vi.fn()} onAdded={onAdded} />);
  fireEvent.change(screen.getByLabelText("Carpeta a analizar"), { target: { value: "C:/x" } });
  fireEvent.click(screen.getByRole("button", { name: "Analizar carpeta" }));
  await screen.findByText(/3 códigos encontrados/);
  return onAdded;
}
const importBtn = () => screen.getByRole("button", { name: /Importar seleccionados/ }) as HTMLButtonElement;

describe("OtomiDialog", () => {
  beforeEach(() => {
    mockInvoke.mockReset();
  });

  it("shows scan summary, existing and invalid names", async () => {
    await run([]);
    expect(screen.getByText(/1 con archivos duplicados · 1 ya en la biblioteca · 1 nombres inválidos/)).toBeTruthy();
    expect(screen.getByText("Ya en la biblioteca")).toBeTruthy();
    expect((screen.getByLabelText("Seleccionar CCCCCC") as HTMLInputElement).checked).toBe(false);
    expect((screen.getByLabelText("Seleccionar AAAAAA") as HTMLInputElement).checked).toBe(true);
  });

  it("lookup updates statuses", async () => {
    await run([row("AAAAAA"), row("BBBBBB", { estado: "no_encontrado" })]);
    expect(screen.getAllByText("Pendiente de búsqueda").length).toBe(2);
    fireEvent.click(screen.getByRole("button", { name: "Buscar seleccionados" }));
    await screen.findByText("Listo para importar");
    expect(screen.getByText("No encontrado")).toBeTruthy();
    expect(mockInvoke).toHaveBeenCalledWith("otomi_lookup", expect.objectContaining({ codes: ["AAAAAA", "BBBBBB"], refresh: false }));
  });

  it("imports only encontrado rows", async () => {
    const onAdded = await run([row("AAAAAA"), row("BBBBBB", { estado: "dudoso" })]);
    fireEvent.click(screen.getByRole("button", { name: "Buscar seleccionados" }));
    await screen.findByText("Dudoso");
    fireEvent.click(importBtn());
    await waitFor(() => expect(onAdded).toHaveBeenCalledWith(1));
    expect(mockInvoke).toHaveBeenCalledWith("otomi_add", { codes: ["AAAAAA"], confirmed: [] });
    expect(screen.getByText("Importado")).toBeTruthy();
  });

  it("requires the confirmation checkbox before importing", async () => {
    await run([row("AAAAAA", { confirmar: ["Título parecido: X"] }), row("BBBBBB", { estado: "no_encontrado" })]);
    fireEvent.click(screen.getByRole("button", { name: "Buscar seleccionados" }));
    await screen.findByText("Requiere confirmación");
    expect(importBtn().disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Ver AAAAAA" }));
    fireEvent.click(await screen.findByLabelText("Confirmo que es un juego distinto"));
    expect(importBtn().disabled).toBe(false);
    fireEvent.click(importBtn());
    await waitFor(() => expect(mockInvoke).toHaveBeenCalledWith("otomi_add", { codes: ["AAAAAA"], confirmed: ["AAAAAA"] }));
  });
});
