import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { invoke } from "@tauri-apps/api/core";
import RyuugamesDialog from "../components/RyuugamesDialog";
import type { GameDetail, RyuugamesPreview } from "../api/types";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn() }));
const mockInvoke = vi.mocked(invoke);

const URL_OK = "https://www.ryuugames.com/eng-kameko/";
const row = { id: 3, titulo: "Kameko", codigo: "RY-4135050", estado: "Sin empezar" };
const preview = (over: Partial<RyuugamesPreview> = {}): RyuugamesPreview => ({
  token: 1, url: URL_OK, titulo: "Kameko", descripcion: "Una historia.", codigo: "RY-4135050", fuente: "Steam",
  identificador: "4135050", coverDataUrl: "data:image/webp;base64,AAAA", avisoImagen: null, porCodigo: [], porTitulo: [],
  tagsEncontrados: ["Action", "Nuevo"], tagsExistentes: ["action"], tagsNuevos: ["Nuevo"], avisoTags: null,
  parecidos: [], idiomaInferido: "Inglés", tipoInferido: "RPG", ...over,
});
const game = { id: 9, titulo: "Kameko", codigo: "RY-4135050" } as GameDetail;

function setup(p: RyuugamesPreview) {
  mockInvoke.mockImplementation(async (cmd: string) => {
    if (cmd === "ryuugames_analyze") return p;
    if (cmd === "ryuugames_add") return game;
    throw new Error("unexpected " + cmd);
  });
}
async function analyze() {
  fireEvent.change(screen.getByLabelText("URL de la publicación"), { target: { value: URL_OK } });
  fireEvent.submit(screen.getByLabelText("URL de la publicación").closest("form")!);
  await screen.findByText("Una historia.");
}
const addBtn = () => screen.queryByRole("button", { name: "Agregar a la biblioteca" }) as HTMLButtonElement | null;

describe("RyuugamesDialog", () => {
  beforeEach(() => {
    mockInvoke.mockReset();
  });

  it("analyzes, shows the preview and adds with the token only", async () => {
    setup(preview());
    const onAdded = vi.fn();
    render(<RyuugamesDialog tipos={["RPG", "Visual Novel"]} idiomas={["Español", "Inglés", "Japonés"]} readOnly={false} onClose={vi.fn()} onAdded={onAdded} />);
    expect(document.activeElement).toBe(screen.getByLabelText("URL de la publicación"));
    await analyze();
    expect(screen.getByText(/Código identificado \(Steam\): 4135050/)).toBeTruthy();
    expect(screen.getByAltText("Portada de Kameko")).toBeTruthy();
    expect(mockInvoke).toHaveBeenCalledWith("ryuugames_analyze", { url: URL_OK });
    fireEvent.click(addBtn()!);
    await waitFor(() => expect(onAdded).toHaveBeenCalledWith(game));
    expect(mockInvoke).toHaveBeenCalledWith("ryuugames_add", { token: 1, confirmTitle: false, idioma: "Inglés", tipo: "RPG" });
  });

  it("shows the tags and sends the language chosen by the user", async () => {
    setup(preview());
    render(<RyuugamesDialog tipos={["RPG", "Visual Novel"]} idiomas={["Español", "Inglés", "Japonés"]} readOnly={false} onClose={vi.fn()} onAdded={vi.fn()} />);
    await analyze();
    expect(screen.getByLabelText("Ya existen en la biblioteca").textContent).toBe("action");
    expect(screen.getByLabelText("Nuevos").textContent).toBe("Nuevo");
    const sel = screen.getByLabelText("Idioma") as HTMLSelectElement;
    expect(sel.value).toBe("Inglés");
    fireEvent.change(sel, { target: { value: "Japonés" } });
    fireEvent.click(addBtn()!);
    await waitFor(() => expect(mockInvoke).toHaveBeenCalledWith("ryuugames_add", { token: 1, confirmTitle: false, idioma: "Japonés", tipo: "RPG" }));
  });

  it("explains missing tags", async () => {
    setup(preview({ tagsEncontrados: [], tagsExistentes: [], tagsNuevos: [] }));
    const { unmount } = render(<RyuugamesDialog tipos={["RPG", "Visual Novel"]} idiomas={[]} readOnly={false} onClose={vi.fn()} onAdded={vi.fn()} />);
    await analyze();
    expect(screen.getByText("Sin tags en la publicación")).toBeTruthy();
    unmount();
    setup(preview({ tagsEncontrados: [], tagsExistentes: [], tagsNuevos: [], avisoTags: "No se pudieron leer los tags: x" }));
    render(<RyuugamesDialog tipos={["RPG", "Visual Novel"]} idiomas={[]} readOnly={false} onClose={vi.fn()} onAdded={vi.fn()} />);
    await analyze();
    expect(screen.getByText("No se pudieron leer los tags: x")).toBeTruthy();
  });

  it("hides the add button when the code already exists", async () => {
    setup(preview({ porCodigo: [row] }));
    render(<RyuugamesDialog tipos={["RPG", "Visual Novel"]} idiomas={["Español", "Inglés", "Japonés"]} readOnly={false} onClose={vi.fn()} onAdded={vi.fn()} />);
    await analyze();
    expect(screen.getByText("Este juego ya existe en tu biblioteca")).toBeTruthy();
    expect(screen.getByText(/id 3: Kameko \| RY-4135050 \| Sin empezar/)).toBeTruthy();
    expect(addBtn()).toBeNull();
  });

  it("requires confirming a title duplicate", async () => {
    setup(preview({ porTitulo: [{ ...row, codigo: "OTRO" }] }));
    render(<RyuugamesDialog tipos={["RPG", "Visual Novel"]} idiomas={["Español", "Inglés", "Japonés"]} readOnly={false} onClose={vi.fn()} onAdded={vi.fn()} />);
    await analyze();
    expect(addBtn()!.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText("Confirmo que es un juego distinto"));
    expect(addBtn()!.disabled).toBe(false);
    fireEvent.click(addBtn()!);
    await waitFor(() => expect(mockInvoke).toHaveBeenCalledWith("ryuugames_add", { token: 1, confirmTitle: true, idioma: "Inglés", tipo: "RPG" }));
  });

  it("editing the URL invalidates the preview", async () => {
    setup(preview());
    render(<RyuugamesDialog tipos={["RPG", "Visual Novel"]} idiomas={["Español", "Inglés", "Japonés"]} readOnly={false} onClose={vi.fn()} onAdded={vi.fn()} />);
    await analyze();
    fireEvent.change(screen.getByLabelText("URL de la publicación"), { target: { value: URL_OK + "x" } });
    expect(screen.queryByText("Una historia.")).toBeNull();
    expect(addBtn()).toBeNull();
  });

  it("cannot add in read-only mode and shows analysis errors", async () => {
    setup(preview());
    const { unmount } = render(<RyuugamesDialog tipos={["RPG", "Visual Novel"]} idiomas={["Español", "Inglés", "Japonés"]} readOnly onClose={vi.fn()} onAdded={vi.fn()} />);
    expect(screen.getByText(/Modo solo lectura/)).toBeTruthy();
    await analyze();
    expect(addBtn()!.disabled).toBe(true);
    unmount();
    mockInvoke.mockRejectedValue({ kind: "InvalidInput", message: "publicación inexistente" });
    render(<RyuugamesDialog tipos={["RPG", "Visual Novel"]} idiomas={["Español", "Inglés", "Japonés"]} readOnly={false} onClose={vi.fn()} onAdded={vi.fn()} />);
    fireEvent.change(screen.getByLabelText("URL de la publicación"), { target: { value: URL_OK } });
    fireEvent.click(screen.getByRole("button", { name: "Analizar" }));
    expect((await screen.findByRole("alert")).textContent).toContain("publicación inexistente");
  });
  it("proposes language and type from the tags and keeps the manual choice", async () => {
    setup(preview({ idiomaInferido: "Japonés", tipoInferido: null }));
    render(<RyuugamesDialog tipos={["RPG", "Visual Novel"]} idiomas={["Inglés", "Japonés"]} readOnly={false} onClose={vi.fn()} onAdded={vi.fn()} />);
    await analyze();
    expect((screen.getByLabelText("Idioma") as HTMLSelectElement).value).toBe("Japonés");
    expect(screen.getByText("Inferido: Japonés (sin tag de inglés)")).toBeTruthy();
    expect((screen.getByLabelText("Tipo") as HTMLSelectElement).value).toBe("RPG");
    expect(screen.getByText("Sin tag de tipo (RPGM, VN…): valor por defecto")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Tipo"), { target: { value: "Visual Novel" } });
    fireEvent.click(addBtn()!);
    await waitFor(() =>
      expect(mockInvoke).toHaveBeenCalledWith("ryuugames_add", { token: 1, confirmTitle: false, idioma: "Japonés", tipo: "Visual Novel" }),
    );
  });

  it("without a code: pending notice, same title blocks, similar titles need confirmation", async () => {
    const noCode = { codigo: "", identificador: "", fuente: "" as const };
    setup(preview(noCode));
    const { unmount } = render(<RyuugamesDialog tipos={[]} idiomas={[]} readOnly={false} onClose={vi.fn()} onAdded={vi.fn()} />);
    await analyze();
    expect(screen.getByText(/Código pendiente/)).toBeTruthy();
    expect(addBtn()!.disabled).toBe(false);
    unmount();
    setup(preview({ ...noCode, porTitulo: [row] }));
    render(<RyuugamesDialog tipos={[]} idiomas={[]} readOnly={false} onClose={vi.fn()} onAdded={vi.fn()} />);
    await analyze();
    expect(screen.getByText("Este juego ya existe en tu biblioteca")).toBeTruthy();
    expect(addBtn()).toBeNull();
  });

  it("without a code, similar titles must be confirmed", async () => {
    setup(preview({ codigo: "", identificador: "", fuente: "", parecidos: [row] }));
    render(<RyuugamesDialog tipos={[]} idiomas={[]} readOnly={false} onClose={vi.fn()} onAdded={vi.fn()} />);
    await analyze();
    expect(screen.getByText("Posibles duplicados (títulos parecidos)")).toBeTruthy();
    expect(addBtn()!.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText("Confirmo que es un juego distinto"));
    expect(addBtn()!.disabled).toBe(false);
  });
});
