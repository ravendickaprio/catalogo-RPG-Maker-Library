import { useEffect, useId, useRef, useState } from "react";
import { open } from "@tauri-apps/plugin-dialog";
import { normalizeError, otomiAdd, otomiCancel, otomiLookup, otomiPreview, otomiScan } from "../api/client";
import type { OtomiAddResult, OtomiPreview, OtomiRow, OtomiScan, ScanProgress } from "../api/types";
import { useDialog } from "../hooks/useDialog";
import { RequestSequencer } from "../lib/requestSequencer";

interface Props {
  readOnly: boolean;
  onClose: () => void;
  /** Se importó al menos un juego: refrescar la biblioteca. */
  onAdded: (count: number) => void;
}

const CHUNK = 500; // máximo de códigos por consulta del backend
const ESTADO_LABEL: Record<OtomiRow["estado"], string> = {
  encontrado: "Listo para importar",
  no_encontrado: "No encontrado",
  dudoso: "Dudoso",
  duplicado: "Duplicado",
  error: "Error de conexión",
};

export default function OtomiDialog({ readOnly, onClose, onAdded }: Props) {
  const uid = useId();
  const { ref, onKeyDown } = useDialog(onClose, "input");
  const [root, setRoot] = useState("");
  const [scan, setScan] = useState<OtomiScan | null>(null);
  const [scanning, setScanning] = useState(false);
  const [progress, setProgress] = useState<ScanProgress | null>(null);
  const [rows, setRows] = useState<Record<string, OtomiRow>>({});
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [confirmed, setConfirmed] = useState<Set<string>>(new Set());
  const [searching, setSearching] = useState<Set<string>>(new Set());
  const [lookup, setLookup] = useState<{ done: number; total: number } | null>(null);
  const [results, setResults] = useState<Record<string, OtomiAddResult>>({});
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [active, setActive] = useState<string | null>(null);
  const [preview, setPreview] = useState<OtomiPreview | null>(null);
  const seq = useRef(new RequestSequencer());
  const activeRef = useRef<string | null>(null);
  activeRef.current = active;
  const cancelled = useRef(false);
  // cerrar con Esc a mitad de un lote no debe dejar la búsqueda corriendo en segundo plano
  useEffect(() => () => void otomiCancel().catch(() => {}), []);

  const busy = scanning || !!lookup || importing;
  const items = scan?.items ?? [];
  const existing = new Map(items.filter((i) => i.existing).map((i) => [i.code, i.existing as string]));
  const imported = (c: string) => results[c]?.ok === true;
  const needsConfirm = (c: string) => (rows[c]?.confirmar.length ?? 0) > 0 && !confirmed.has(c);
  const importable = items.filter((i) => selected.has(i.code) && rows[i.code]?.estado === "encontrado" && !imported(i.code) && !needsConfirm(i.code));

  const pick = async () => {
    try {
      const sel = await open({ directory: true, multiple: false });
      if (typeof sel === "string") setRoot(sel);
    } catch (e) {
      setError(normalizeError(e).message);
    }
  };

  const analyze = async () => {
    if (busy || !root.trim()) return;
    setError(null);
    setScan(null);
    setRows({});
    setResults({});
    setConfirmed(new Set());
    setActive(null);
    setPreview(null);
    setProgress(null);
    setScanning(true);
    try {
      const r = await otomiScan(root.trim(), setProgress);
      setScan(r);
      setSelected(new Set(r.items.filter((i) => !i.existing).map((i) => i.code)));
    } catch (e) {
      setError(normalizeError(e).message);
    } finally {
      setScanning(false);
    }
  };

  const search = async (refresh: boolean) => {
    const codes = items.filter((i) => selected.has(i.code) && !i.existing && !imported(i.code)).map((i) => i.code);
    if (busy || !codes.length) return;
    setError(null);
    cancelled.current = false;
    setSearching(new Set(codes));
    setLookup({ done: 0, total: codes.length });
    try {
      for (let off = 0; off < codes.length && !cancelled.current; off += CHUNK) {
        const chunk = codes.slice(off, off + CHUNK);
        const apply = (r: OtomiRow) => {
          setRows((p) => ({ ...p, [r.code]: r }));
          setSearching((p) => {
            const n = new Set(p);
            n.delete(r.code);
            return n;
          });
        };
        const all = await otomiLookup(chunk, refresh, (p) => {
          setLookup({ done: off + p.done, total: codes.length });
          if (p.row) apply(p.row);
          if (p.row && p.row.code === activeRef.current) show(p.row.code, true);
        });
        all.forEach(apply);
      }
    } catch (e) {
      setError(normalizeError(e).message);
    } finally {
      setSearching(new Set());
      setLookup(null);
    }
  };

  const cancel = () => {
    cancelled.current = true;
    void otomiCancel().catch(() => {});
  };

  const show = (code: string, known = !!rows[code]) => {
    const t = seq.current.next();
    setActive(code);
    setPreview(null);
    if (!known) return;
    otomiPreview(code).then(
      (p) => seq.current.isLatest(t) && setPreview(p),
      (e) => seq.current.isLatest(t) && setError(normalizeError(e).message),
    );
  };

  const doImport = async () => {
    const codes = importable.map((i) => i.code);
    if (importing || !codes.length) return;
    setImporting(true);
    setError(null);
    try {
      const res = await otomiAdd(codes, codes.filter((c) => confirmed.has(c)));
      setResults((p) => ({ ...p, ...Object.fromEntries(res.map((r) => [r.code, r])) }));
      const ok = res.filter((r) => r.ok).length;
      if (ok) onAdded(ok);
    } catch (e) {
      setError(normalizeError(e).message);
    } finally {
      setImporting(false);
    }
  };

  const toggle = (code: string) =>
    setSelected((p) => {
      const n = new Set(p);
      if (!n.delete(code)) n.add(code);
      return n;
    });
  const toggleConfirm = (code: string) =>
    setConfirmed((p) => {
      const n = new Set(p);
      if (!n.delete(code)) n.add(code);
      return n;
    });

  const importStatus = (c: string): string => {
    const r = results[c];
    if (r) return r.ok ? "Importado" : `Error: ${r.error ?? "no se pudo importar"}`;
    if (existing.has(c)) return "Ya en la biblioteca";
    return "";
  };
  const searchStatus = (c: string): string => {
    const r = rows[c];
    if (existing.has(c)) return "";
    if (searching.has(c) && !r) return "Buscando en Otomi Games…";
    if (!r) return "Pendiente de búsqueda";
    if (r.estado === "encontrado") return r.confirmar.length ? "Requiere confirmación" : ESTADO_LABEL.encontrado;
    if (r.estado === "duplicado") return `Duplicado${r.duplicadoPor ? ` (${r.duplicadoPor})` : ""}`;
    if (r.estado === "error") return `${ESTADO_LABEL.error}${r.error ? `: ${r.error}` : ""}`;
    return ESTADO_LABEL[r.estado];
  };

  const dupFiles = items.filter((i) => i.paths.length > 1).length;
  const activeRow = active ? rows[active] : undefined;
  const activePaths = items.find((i) => i.code === active)?.paths ?? [];

  return (
    <div className="backdrop" onMouseDown={(e) => e.target === e.currentTarget && !busy && onClose()}>
      <div ref={ref} className="dialog import-dialog" role="dialog" aria-modal="true" aria-labelledby={`${uid}-t`} tabIndex={-1} onKeyDown={onKeyDown}>
        <h2 id={`${uid}-t`}>Importar Otomi Games</h2>
        {readOnly && (
          <p className="note" role="note">
            Modo solo lectura: se puede analizar y buscar, pero no importar.
          </p>
        )}
        <div className="form-row">
          <label htmlFor={`${uid}-root`}>Carpeta a analizar</label>
          <div className="inline-row">
            <input id={`${uid}-root`} type="text" value={root} disabled={scanning} placeholder="Ruta absoluta de la carpeta" onChange={(e) => setRoot(e.target.value)} onKeyDown={(e) => e.key === "Enter" && (e.preventDefault(), void analyze())} />
            <button type="button" disabled={busy} onClick={() => void pick()}>
              Elegir carpeta…
            </button>
            <button type="button" className="primary" disabled={busy || !root.trim()} onClick={() => void analyze()}>
              Analizar carpeta
            </button>
          </div>
        </div>
        <p className="note">Por defecto: Página Otome · Idioma Japonés · Tipo Otro · Tag otomi. La red solo se usa al pulsar «Buscar».</p>
        {scanning && (
          <div role="status" aria-live="polite" className="import-progress">
            <p>
              Analizando… {progress?.scanned ?? 0} entradas, {progress?.candidates ?? 0} candidatos
            </p>
            <p className="path-text">{progress?.currentDir ?? ""}</p>
            <button type="button" onClick={cancel}>
              Cancelar
            </button>
          </div>
        )}
        {error && (
          <p className="field-error" role="alert">
            {error}
          </p>
        )}

        {scan && (
          <section aria-label="Resultado del análisis">
            <p role="status">
              {items.length} códigos encontrados · {dupFiles} con archivos duplicados · {existing.size} ya en la biblioteca · {scan.invalid.length} nombres inválidos
              {scan.cancelled ? " · análisis cancelado" : ""}
            </p>
            {scan.truncated && (
              <p className="banner error" role="alert">
                Resultado truncado: hay más candidatos que el límite de análisis.
              </p>
            )}
            {scan.invalid.length > 0 && (
              <details>
                <summary>Nombres inválidos ({scan.invalid.length})</summary>
                <ul>
                  {scan.invalid.map((p) => (
                    <li key={p} className="path-text">
                      {p}
                    </li>
                  ))}
                </ul>
              </details>
            )}
            <div className="inline-row import-controls">
              <button type="button" disabled={busy} onClick={() => setSelected(new Set(items.filter((i) => !i.existing && !imported(i.code)).map((i) => i.code)))}>
                Seleccionar todos
              </button>
              <button type="button" disabled={busy} onClick={() => setSelected(new Set())}>
                Ninguno
              </button>
              <button type="button" disabled={busy} onClick={() => setSelected(new Set(items.filter((i) => !i.existing && !rows[i.code]).map((i) => i.code)))}>
                Solo pendientes
              </button>
              <button type="button" className="primary" disabled={busy || selected.size === 0} onClick={() => void search(false)}>
                Buscar seleccionados
              </button>
              <button type="button" disabled={busy || selected.size === 0} onClick={() => void search(true)}>
                Volver a consultar
              </button>
            </div>
            {lookup && (
              <div role="status" aria-live="polite" className="import-progress">
                <progress max={lookup.total} value={lookup.done} aria-label="Progreso de la búsqueda" /> {lookup.done}/{lookup.total}{" "}
                <button type="button" onClick={cancel}>
                  Cancelar
                </button>
              </div>
            )}
            {/* shortcut: tabla simple sin virtualizar (hasta unos cientos de filas); virtualizar con useVirtualizer como ImportDialog si se esperan miles */}
            {items.length ? (
              <table className="maint-table" aria-label="Códigos de Otomi Games">
                <thead>
                  <tr>
                    <th scope="col">Sel.</th>
                    <th scope="col">Código local</th>
                    <th scope="col">RJ</th>
                    <th scope="col">Título japonés</th>
                    <th scope="col">Búsqueda</th>
                    <th scope="col">Importación</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((i) => (
                    <tr key={i.code} aria-selected={active === i.code}>
                      <td>
                        <input type="checkbox" aria-label={`Seleccionar ${i.code}`} checked={selected.has(i.code)} disabled={busy || !!i.existing || imported(i.code)} onChange={() => toggle(i.code)} />
                      </td>
                      <td>
                        <button type="button" className="link-btn" aria-label={`Ver ${i.code}`} onClick={() => show(i.code)}>
                          {i.code}
                        </button>
                      </td>
                      <td>{rows[i.code]?.rj}</td>
                      <td>{rows[i.code]?.titulo}</td>
                      <td>{searchStatus(i.code)}</td>
                      <td>{importStatus(i.code)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="empty">No se encontraron archivos ni carpetas otomi-games.com_…</p>
            )}
            {active && (
              <section aria-label="Detalle" className="suggest-body">
                <div className="cover-box">{preview?.coverDataUrl ? <img src={preview.coverDataUrl} alt={`Portada de ${preview.titulo}`} /> : null}</div>
                <div className="suggest-info">
                  <h3 className="suggest-game-title">{activeRow?.titulo || active}</h3>
                  {!activeRow && <p className="note">Todavía no se consultó este juego.</p>}
                  {activeRow?.url && <p className="path-text">{activeRow.url}</p>}
                  {preview && <p className="description scroll">{preview.descripcion}</p>}
                  {activeRow?.avisos.map((a) => (
                    <p key={a} className="note">
                      {a}
                    </p>
                  ))}
                  {activeRow && activeRow.confirmar.length > 0 && (
                    <div className="warn" role="alert">
                      <ul>
                        {activeRow.confirmar.map((c) => (
                          <li key={c}>{c}</li>
                        ))}
                      </ul>
                      <label className="check">
                        <input type="checkbox" checked={confirmed.has(active)} onChange={() => toggleConfirm(active)} /> Confirmo que es un juego distinto
                      </label>
                    </div>
                  )}
                  {activePaths.map((p) => (
                    <p key={p} className="path-text">
                      {p}
                    </p>
                  ))}
                </div>
              </section>
            )}
          </section>
        )}
        <div className="dialog-actions">
          <button type="button" disabled={busy} onClick={onClose}>
            Cerrar
          </button>
          <button type="button" className="primary" disabled={readOnly || busy || importable.length === 0} onClick={() => void doImport()}>
            Importar seleccionados ({importable.length})
          </button>
        </div>
      </div>
    </div>
  );
}
