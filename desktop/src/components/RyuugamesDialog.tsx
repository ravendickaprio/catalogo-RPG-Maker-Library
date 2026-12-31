import { useId, useRef, useState } from "react";
import { normalizeError, ryuugamesAdd, ryuugamesAnalyze } from "../api/client";
import type { DupRow, GameDetail, RyuugamesPreview } from "../api/types";
import { useDialog } from "../hooks/useDialog";
import { RequestSequencer } from "../lib/requestSequencer";

interface Props {
  readOnly: boolean;
  idiomas: string[];
  tipos: string[];
  onClose: () => void;
  onAdded: (game: GameDetail) => void;
}

function Dups({ rows }: { rows: DupRow[] }) {
  return (
    <ul>
      {rows.map((r) => (
        <li key={r.id}>
          id {r.id}: {r.titulo} | {r.codigo} | {r.estado}
        </li>
      ))}
    </ul>
  );
}

function TagList({ label, tags }: { label: string; tags: string[] }) {
  if (!tags.length) return null;
  return (
    <>
      <p className="cell-muted">
        {label} ({tags.length})
      </p>
      <ul className="tags" aria-label={label}>
        {tags.map((t) => (
          <li key={t}>{t}</li>
        ))}
      </ul>
    </>
  );
}

/** Select whose list always contains the current value (it may not exist in the library yet). */
function Choice({ id, label, value, options, hint, onChange }: { id: string; label: string; value: string; options: string[]; hint: string; onChange: (v: string) => void }) {
  return (
    <div className="form-row">
      <label htmlFor={id}>{label}</label>
      <select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
        {(options.includes(value) ? options : [value, ...options]).map((o) => (
          <option key={o} value={o}>
            {o}
          </option>
        ))}
      </select>
      <span className="cell-muted">{hint}</span>
    </div>
  );
}

export default function RyuugamesDialog({ readOnly, idiomas, tipos, onClose, onAdded }: Props) {
  const uid = useId();
  const { ref, onKeyDown } = useDialog(onClose, "input");
  const [url, setUrl] = useState("");
  const [preview, setPreview] = useState<RyuugamesPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  // propuestos por los tags al analizar; el usuario puede cambiarlos antes de agregar
  const [idioma, setIdioma] = useState("Inglés");
  const [tipo, setTipo] = useState("RPG");
  const seq = useRef(new RequestSequencer());

  const reset = (v: string) => {
    seq.current.invalidate(); // a response for the previous URL must not show up
    setUrl(v);
    setPreview(null);
    setConfirmed(false);
    setError(null);
    setBusy(false);
  };

  const analyze = () => {
    if (busy || !url.trim()) return;
    const t = seq.current.next();
    setPreview(null);
    setConfirmed(false);
    setError(null);
    setBusy(true);
    ryuugamesAnalyze(url).then(
      (p) => {
        if (!seq.current.isLatest(t)) return;
        setPreview(p);
        setIdioma(p.idiomaInferido ?? "Inglés");
        setTipo(p.tipoInferido ?? "RPG");
        setBusy(false);
      },
      (e) => {
        if (!seq.current.isLatest(t)) return;
        setError(normalizeError(e).message);
        setBusy(false);
      },
    );
  };

  const add = () => {
    if (!preview || busy) return;
    const t = seq.current.next();
    setBusy(true);
    setError(null);
    ryuugamesAdd(preview.token, confirmed, idioma, tipo).then(
      onAdded, // aunque se editara la URL mientras tanto: la fila ya se agregó y hay que refrescar
      (e) => {
        if (!seq.current.isLatest(t)) return;
        setError(normalizeError(e).message);
        setBusy(false);
      },
    );
  };

  const pending = !!preview && !preview.codigo;
  // sin código, un título idéntico es el mismo juego; uno parecido pide confirmación
  const sameRows = !preview ? [] : preview.porCodigo.length || !pending ? preview.porCodigo : preview.porTitulo;
  const similarRows = !preview ? [] : pending ? preview.parecidos : preview.porTitulo;
  const exists = sameRows.length > 0;
  const similar = !exists && similarRows.length > 0;
  const canAdd = !!preview && !busy && !readOnly && !exists && (!similar || confirmed);

  return (
    <div className="backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div ref={ref} className="dialog" role="dialog" aria-modal="true" aria-labelledby={`${uid}-t`} tabIndex={-1} onKeyDown={onKeyDown}>
        <h2 id={`${uid}-t`}>Importar desde Ryuugames (URL)</h2>
        {readOnly && (
          <p className="note" role="status">
            Modo solo lectura: puedes analizar una URL, pero no agregar el juego.
          </p>
        )}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            analyze();
          }}
        >
          <label htmlFor={`${uid}-u`}>URL de la publicación</label>
          <div className="dialog-actions">
            <input
              id={`${uid}-u`}
              type="text"
              inputMode="url"
              spellCheck={false}
              style={{ flex: 1 }}
              placeholder="https://www.ryuugames.com/…"
              value={url}
              onChange={(e) => reset(e.target.value)}
            />
            <button type="submit" disabled={busy || !url.trim()}>
              Analizar
            </button>
          </div>
        </form>
        <p className="note">Al analizar, la app consulta ryuugames.com una vez. No se agrega nada hasta que lo confirmes.</p>
        {busy && (
          <p className="empty" role="status">
            Consultando la publicación…
          </p>
        )}
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        {preview && (
          <div className="suggest-body">
            <div className="cover-box">
              {preview.coverDataUrl ? <img src={preview.coverDataUrl} alt={`Portada de ${preview.titulo}`} /> : null}
            </div>
            <div className="suggest-info">
              <h3 className="suggest-game-title">{preview.titulo}</h3>
              {pending ? (
                <p className="note">
                  Código pendiente: la publicación no tiene código RJ, VNDB, DLsite, Steam ni FANZA reconocible. Se agregará sin código; asígnalo después a mano.
                </p>
              ) : (
                <p className="cell-muted">
                  Código identificado ({preview.fuente}): {preview.identificador}. Se guardará con el código {preview.codigo}.
                </p>
              )}
              {preview.avisoImagen && <p className="note">{preview.avisoImagen}</p>}
              <p className="description scroll">{preview.descripcion}</p>
              <Choice
                id={`${uid}-i`}
                label="Idioma"
                value={idioma}
                options={idiomas}
                onChange={setIdioma}
                hint={preview.idiomaInferido ? `Inferido: ${preview.idiomaInferido} (${preview.idiomaInferido === "Inglés" ? "tag de inglés" : "sin tag de inglés"})` : "No inferido (tags ilegibles): valor por defecto"}
              />
              <Choice
                id={`${uid}-g`}
                label="Tipo"
                value={tipo}
                options={tipos}
                onChange={setTipo}
                hint={preview.tipoInferido ? `Inferido por tags: ${preview.tipoInferido}` : "Sin tag de tipo (RPGM, VN…): valor por defecto"}
              />
              <h4>Tags</h4>
              {preview.avisoTags && <p className="note">{preview.avisoTags}</p>}
              {preview.tagsEncontrados.length === 0 && !preview.avisoTags && <p className="cell-muted">Sin tags en la publicación</p>}
              <TagList label="Ya existen en la biblioteca" tags={preview.tagsExistentes} />
              <TagList label="Nuevos" tags={preview.tagsNuevos} />
            </div>
          </div>
        )}
        {exists && preview && (
          <div className="error-text" role="alert">
            <strong>Este juego ya existe en tu biblioteca</strong>
            <Dups rows={sameRows} />
          </div>
        )}
        {similar && preview && (
          <div className="warn" role="alert">
            <strong>{pending ? "Posibles duplicados (títulos parecidos)" : "Hay juegos con el mismo título"}</strong>
            <Dups rows={similarRows} />
            <label className="check">
              <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} /> Confirmo que es un juego distinto
            </label>
          </div>
        )}
        <div className="dialog-actions">
          <button type="button" onClick={onClose}>
            Cerrar
          </button>
          {preview && !exists && (
            <button type="button" className="primary" disabled={!canAdd} onClick={add}>
              Agregar a la biblioteca
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
