//! Importar juegos descargados de otomi-games.com: los archivos locales se llaman
//! `otomi-games.com_<CODE>.rar|zip|7z`; el código se busca en la API REST de WordPress del sitio
//! y solo se acepta la publicación cuyo contenido enlaza exactamente ese archivo.
//! Red solo por acción explícita del usuario, una solicitud cada vez y con pausas.
use crate::error::AppError;
use crate::importer::RawScan;
use crate::models::GameDetail;
use crate::ryuugames::{clasificar_tags, find_dups, unescape};
use crate::{images, repo, search, write};
use base64::Engine;
use regex::Regex;
use rusqlite::{params, Connection, OptionalExtension};
use serde::Serialize;
use serde_json::Value;
use std::collections::{BTreeMap, HashMap};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, LazyLock, Mutex};
use std::time::{Duration, Instant};

const SITE: &str = "https://otomi-games.com/wp-json/wp/v2";
const JSON_MAX: u64 = 8 * 1024 * 1024;
const IMG_MAX: u64 = 15 * 1024 * 1024;
const RETRIES: u32 = 2;
const RETRY_PAUSE: Duration = if cfg!(test) {
    Duration::ZERO
} else {
    Duration::from_secs(2)
};
pub const GAME_PAUSE: Duration = Duration::from_millis(1500);
pub const MAX_CODES: usize = 500;
const AVISO_AVIF: &str =
    "La portada está en formato AVIF y la app no puede convertirla: se agregará sin imagen.";

macro_rules! rx {
    ($p:expr) => {{
        static R: LazyLock<Regex> = LazyLock::new(|| Regex::new($p).unwrap());
        &*R
    }};
}

fn bad(msg: impl Into<String>) -> AppError {
    AppError::InvalidInput(msg.into())
}

// Una sola operación de Otomi a la vez (escaneo o consulta), cancelable.
pub static BUSY: AtomicBool = AtomicBool::new(false);
pub static CANCEL: AtomicBool = AtomicBool::new(false);

pub fn request_cancel() {
    CANCEL.store(true, Ordering::SeqCst);
}

/// Estado en memoria por código (MAYÚSCULAS): rutas locales y última consulta (con portada).
#[derive(Default)]
pub struct OtomiEntry {
    pub paths: Vec<String>,
    pub lookup: Option<Lookup>,
}
pub type OtomiState = Arc<Mutex<HashMap<String, OtomiEntry>>>;

// ---------------------------------------------------------------- escaneo
/// `otomi-games.com_<CODE>` (sin extensión), prefijo sin distinguir mayúsculas.
pub fn code_from_name(name: &str) -> Option<String> {
    rx!(r"(?i)^otomi-games\.com_([A-Za-z0-9]{6,12})$")
        .captures(name)
        .map(|c| c[1].to_ascii_uppercase())
}

/// También decide qué carpetas son candidatas del escaneo (`scan_tree` solo toma las de código RY).
pub fn empieza_otomi(name: &str) -> bool {
    name.get(..11)
        .is_some_and(|p| p.eq_ignore_ascii_case("otomi-games"))
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ScanItem {
    pub code: String,
    pub paths: Vec<String>,
    /// Identificador local que ya coincide (código o ruta) y el juego, si lo hay.
    pub existing: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct OtomiScan {
    pub items: Vec<ScanItem>,
    pub invalid: Vec<String>,
    pub scanned: u64,
    pub cancelled: bool,
    pub truncated: bool,
}

pub fn build_scan(conn: &Connection, raw: RawScan) -> Result<OtomiScan, AppError> {
    let mut por_codigo: BTreeMap<String, Vec<String>> = BTreeMap::new();
    let mut invalid = Vec::new();
    for c in raw.candidates {
        let path = c.path.to_string_lossy().into_owned();
        match code_from_name(&c.name) {
            Some(code) => por_codigo.entry(code).or_default().push(path),
            None if empieza_otomi(&c.name) => invalid.push(path),
            None => {}
        }
    }
    let mut items = Vec::new();
    for (code, paths) in por_codigo {
        let existing = local_dup(conn, &code)?;
        items.push(ScanItem {
            code,
            paths,
            existing,
        });
    }
    Ok(OtomiScan {
        items,
        invalid,
        scanned: raw.scanned,
        cancelled: raw.cancelled,
        truncated: raw.truncated,
    })
}

// ---------------------------------------------------------------- duplicados
fn primero(conn: &Connection, sql: &str, p: &str) -> Result<Option<(i64, String)>, AppError> {
    let mut st = conn.prepare(sql)?;
    let mut rows = st.query_map([p], |r| {
        Ok((
            r.get(0)?,
            r.get::<_, Option<String>>(1)?.unwrap_or_default(),
        ))
    })?;
    Ok(rows.next().transpose()?)
}

/// Duplicado local por código `OT-<CODE>` o por el nombre del archivo en `ruta` (sin red).
fn local_dup(conn: &Connection, code: &str) -> Result<Option<String>, AppError> {
    let low = code.to_ascii_lowercase();
    let sql = format!(
        "SELECT id, titulo FROM juegos WHERE {} = ?1 LIMIT 1",
        write::norm_expr("codigo")
    );
    if let Some((id, t)) = primero(conn, &sql, &format!("ot{low}"))? {
        return Ok(Some(format!("código OT-{code}: id {id} «{t}»")));
    }
    // LIKE preselecciona; el segmento exacto evita que un código sea prefijo de otro más largo
    let mut st =
        conn.prepare("SELECT id, titulo, ruta FROM juegos WHERE ruta LIKE ?1 ESCAPE '\\'")?;
    let mut rows = st.query([format!("%otomi-games.com\\_{low}%")])?;
    while let Some(r) = rows.next()? {
        let ruta: String = r.get::<_, Option<String>>(2)?.unwrap_or_default();
        let mismo = ruta.split(['\\', '/']).any(|seg| {
            code_from_name(&crate::importer::file_stem_of_ruta(seg)).as_deref() == Some(code)
        });
        if mismo {
            let (id, t): (i64, Option<String>) = (r.get(0)?, r.get(1)?);
            return Ok(Some(format!(
                "ruta otomi-games.com_{code}: id {id} «{}»",
                t.unwrap_or_default()
            )));
        }
    }
    Ok(None)
}

#[derive(Debug, Default)]
pub struct DupInfo {
    pub bloqueo: Option<String>,
    pub confirmar: Vec<String>,
}

/// Duplicados de un juego consultado: bloqueantes (código local o RJ) y los que piden confirmar
/// (mismo RJ ya importado de Ryuugames, o mismo título).
pub fn check_dups(conn: &Connection, l: &Lookup) -> Result<DupInfo, AppError> {
    let mut d = DupInfo {
        bloqueo: local_dup(conn, &l.code)?,
        ..Default::default()
    };
    let rj = l.rj.to_ascii_lowercase();
    if d.bloqueo.is_none() && !rj.is_empty() {
        let sql = format!(
            "SELECT id, titulo FROM juegos WHERE {} IN (?1, ?2) LIMIT 1",
            write::norm_expr("codigo")
        );
        let hit = conn
            .query_row(&sql, [format!("ot{rj}"), rj.clone()], |r| {
                Ok((r.get::<_, i64>(0)?, r.get::<_, Option<String>>(1)?))
            })
            .optional()?;
        d.bloqueo = hit.map(|(id, t)| format!("RJ {}: id {id} «{}»", l.rj, t.unwrap_or_default()));
    }
    if d.bloqueo.is_some() {
        return Ok(d);
    }
    let (por_codigo, por_titulo, _) = find_dups(conn, &l.rj, &l.titulo)?;
    // por_codigo cubre 'ry'+rj y el RJ pelado (este ya bloqueó arriba)
    for r in por_codigo
        .iter()
        .filter(|r| search::normalize_code(&r.codigo) == format!("ry{rj}"))
    {
        d.confirmar.push(format!(
            "ya importado desde Ryuugames: id {} «{}»",
            r.id, r.titulo
        ));
    }
    for r in &por_titulo {
        d.confirmar
            .push(format!("mismo título: id {} «{}»", r.id, r.titulo));
    }
    Ok(d)
}

// ---------------------------------------------------------------- consulta
#[derive(Debug, Clone, Default)]
pub struct Lookup {
    pub code: String,
    /// encontrado | no_encontrado | dudoso | duplicado | error
    pub estado: &'static str,
    pub url: String,
    pub slug: String,
    pub rj: String,
    pub titulo: String,
    pub descripcion: String,
    pub codigo: String,
    pub cover: Option<Vec<u8>>,
    pub avisos: Vec<String>,
    pub duplicado_por: Option<String>,
    pub confirmar: Vec<String>,
    pub error: Option<String>,
    /// El sitio bloqueó la solicitud: el lote debe detenerse.
    pub bloqueado: bool,
}

/// GET de Otomi: sin seguir redirecciones, así nunca se sale del host ya validado.
pub fn http_get(url: &str, max: u64) -> Result<Vec<u8>, AppError> {
    crate::ryuugames::get_with(url, max, false)
}

// shortcut: http_get informa el bloqueo solo como texto; se detecta por él mientras no haya un tipo de error propio
fn es_bloqueo(e: &AppError) -> bool {
    e.to_string().contains("bloqueó la solicitud")
}

/// Hasta `RETRIES` reintentos ante errores de conexión o HTTP 5xx; un bloqueo nunca se reintenta.
fn fetch(
    get: &impl Fn(&str, u64) -> Result<Vec<u8>, AppError>,
    url: &str,
    max: u64,
) -> Result<Vec<u8>, AppError> {
    let mut n = 0;
    loop {
        match get(url, max) {
            Err(e) if n < RETRIES && !es_bloqueo(&e) => {
                let m = e.to_string();
                if !(m.starts_with("conexión") || m.starts_with("HTTP 5")) {
                    return Err(e);
                }
                n += 1;
                std::thread::sleep(RETRY_PAUSE);
            }
            r => return r,
        }
    }
}

/// Texto de `tab-info-about-content` sin la lista `<ul>` de metadatos. `None` si no hay panel.
fn descripcion(html: &str) -> Option<String> {
    let panel = rx!(r#"(?s)<div[^>]*\bid\s*=\s*["']tab-info-about-content["'][^>]*>(.*?)</div>"#)
        .captures(html)?
        .get(1)?
        .as_str();
    // el panel termina en el primer </div>: si dentro hay otro <div>, el texto pudo quedar cortado
    if panel.contains("<div") {
        return Some(String::new());
    }
    // la lista final (Title, Developer…) son metadatos, no descripción
    let panel = panel.split("<ul").next().unwrap_or(panel);
    let t = rx!(r"(?i)<br\s*/?>").replace_all(panel, "\n");
    let t = rx!(r"(?i)</p\s*>").replace_all(&t, "\n\n");
    let t = unescape(&rx!(r"(?s)<[^>]*>").replace_all(&t, ""));
    let t = t.lines().map(str::trim).collect::<Vec<_>>().join("\n");
    Some(rx!(r"\n{3,}").replace_all(&t, "\n\n").trim().to_string())
}

/// Dirección https de otomi-games.com (o subdominio); cualquier otra se rechaza.
fn url_propia(raw: &str) -> Option<url::Url> {
    let u = url::Url::parse(raw).ok()?;
    let host = u.host_str()?;
    (u.scheme() == "https"
        && u.port().is_none()
        && (host == "otomi-games.com" || host.ends_with(".otomi-games.com")))
    .then_some(u)
}

pub fn lookup(
    code: &str,
    get: impl Fn(&str, u64) -> Result<Vec<u8>, AppError>,
    dups: impl Fn(&Lookup) -> Result<DupInfo, AppError>,
) -> Lookup {
    let mut l = Lookup {
        code: code.to_string(),
        estado: "error",
        ..Default::default()
    };
    if let Err(e) = analizar(&mut l, &get, &dups) {
        l.estado = "error";
        l.bloqueado = es_bloqueo(&e);
        l.error = Some(e.to_string());
    }
    l
}

fn analizar(
    l: &mut Lookup,
    get: &impl Fn(&str, u64) -> Result<Vec<u8>, AppError>,
    dups: &impl Fn(&Lookup) -> Result<DupInfo, AppError>,
) -> Result<(), AppError> {
    if !rx!(r"^[A-Za-z0-9]{6,12}$").is_match(&l.code) {
        return Err(bad("código de Otomi no válido"));
    }
    let mut api = url::Url::parse(&format!("{SITE}/posts")).expect("constante válida");
    api.query_pairs_mut()
        .append_pair("search", &l.code)
        .append_pair("per_page", "20")
        .append_pair("_fields", "id,slug,link,title,content,featured_media");
    let posts: Value = serde_json::from_slice(&fetch(get, api.as_str(), JSON_MAX)?)
        .map_err(|_| bad("respuesta inesperada del sitio"))?;
    // la búsqueda es difusa: solo vale la publicación que enlaza exactamente este archivo
    let enlace = Regex::new(&format!(
        r"(?i)otomi-games\.com_{}\.(?:rar|zip|7z)(?:[^A-Za-z0-9]|$)",
        regex::escape(&l.code)
    ))
    .expect("código validado");
    let mut ids = std::collections::HashSet::new();
    let hits: Vec<&Value> = posts
        .as_array()
        .into_iter()
        .flatten()
        .filter(|p| enlace.is_match(p["content"]["rendered"].as_str().unwrap_or("")))
        .filter(|p| ids.insert(p["id"].to_string()))
        .collect();
    let post = match hits.as_slice() {
        [] => {
            l.estado = "no_encontrado";
            return Ok(());
        }
        [p] => *p,
        varios => {
            l.estado = "dudoso";
            l.avisos.push(format!(
                "{} publicaciones enlazan este archivo; no se elige ninguna: {}",
                varios.len(),
                varios
                    .iter()
                    .filter_map(|p| p["link"].as_str())
                    .collect::<Vec<_>>()
                    .join(", ")
            ));
            return Ok(());
        }
    };
    l.url = post["link"].as_str().unwrap_or("").to_string();
    l.slug = post["slug"].as_str().unwrap_or("").to_string();
    let title = unescape(post["title"]["rendered"].as_str().unwrap_or(""));
    l.titulo = rx!(r"(?:\s*\[[^\]]*\])+\s*$")
        .replace(&title, "")
        .trim()
        .to_string();
    if l.titulo.is_empty() {
        return Err(bad("la publicación no tiene un título utilizable"));
    }
    let mut rjs: Vec<String> = rx!(r"\[[^\]]*\]")
        .find_iter(&title)
        .filter_map(|g| rx!(r"(?i)\brj(?:\d{8}|\d{6})\b").find(g.as_str()))
        .map(|m| m.as_str().to_ascii_uppercase())
        .collect();
    rjs.sort();
    rjs.dedup();
    if let Some(s) = rx!(r"(?i)^rj(?:\d{8}|\d{6})$")
        .find(&l.slug)
        .map(|m| m.as_str().to_ascii_uppercase())
    {
        rjs.push(s);
        rjs.sort();
        rjs.dedup();
    }
    if rjs.len() > 1 {
        l.estado = "dudoso";
        l.avisos.push(format!(
            "el título y el slug dan RJ distintos: {}",
            rjs.join(", ")
        ));
        return Ok(());
    }
    l.rj = rjs.pop().unwrap_or_default();
    l.codigo = format!(
        "OT-{}",
        if l.rj.is_empty() {
            l.code.to_ascii_uppercase()
        } else {
            l.rj.clone()
        }
    );
    match descripcion(post["content"]["rendered"].as_str().unwrap_or("")) {
        Some(d) if d.is_empty() => l
            .avisos
            .push("estructura no reconocida: la descripción está vacía o anidada; revísala".into()),
        Some(d) => l.descripcion = d,
        None => l
            .avisos
            .push("estructura no reconocida: no se encontró la descripción".into()),
    }
    l.estado = "encontrado";
    let d = dups(l)?;
    if let Some(b) = d.bloqueo {
        l.estado = "duplicado";
        l.duplicado_por = Some(b);
        return Ok(()); // no se descarga la portada
    }
    l.confirmar = d.confirmar;
    portada(l, post["featured_media"].as_u64().unwrap_or(0), get);
    Ok(())
}

/// Descarga la portada; cualquier fallo solo avisa (el juego se agrega sin imagen).
fn portada(l: &mut Lookup, media: u64, get: &impl Fn(&str, u64) -> Result<Vec<u8>, AppError>) {
    if media == 0 {
        l.avisos.push("la publicación no tiene portada".into());
        return;
    }
    let mut api = url::Url::parse(&format!("{SITE}/media/{media}")).expect("constante válida");
    api.query_pairs_mut()
        .append_pair("_fields", "source_url,mime_type");
    let res = fetch(get, api.as_str(), JSON_MAX).and_then(|b| {
        let v: Value = serde_json::from_slice(&b).map_err(|_| bad("respuesta inesperada"))?;
        let u = url_propia(v["source_url"].as_str().unwrap_or(""))
            .ok_or_else(|| bad("la dirección de la portada no es de otomi-games.com"))?;
        if u.path().to_ascii_lowercase().ends_with(".avif") {
            l.avisos.push(AVISO_AVIF.into());
            return Ok(None);
        }
        let bytes = fetch(get, u.as_str(), IMG_MAX)?;
        images::process_cover(&bytes).map(Some)
    });
    match res {
        Ok(c) => l.cover = c,
        Err(e) => {
            l.bloqueado |= es_bloqueo(&e);
            l.avisos.push(format!(
                "la portada no se pudo obtener ({e}); se agregará sin imagen"
            ));
        }
    }
}

/// Consulta `codes` de uno en uno con pausa entre juegos; se detiene al cancelar o si el sitio
/// bloquea. `sink` recibe cada resultado (para guardarlo y emitir progreso).
pub fn batch(
    codes: &[String],
    cancel: &AtomicBool,
    pausa: Duration,
    mut one: impl FnMut(&str) -> Lookup,
    mut sink: impl FnMut(&str, &Lookup),
) {
    for (i, c) in codes.iter().enumerate() {
        let fin = Instant::now() + if i > 0 { pausa } else { Duration::ZERO };
        while Instant::now() < fin && !cancel.load(Ordering::SeqCst) {
            std::thread::sleep(Duration::from_millis(50).min(fin - Instant::now()));
        }
        if cancel.load(Ordering::SeqCst) {
            break;
        }
        let l = one(c);
        sink(c, &l);
        if l.bloqueado {
            break;
        }
    }
}

// ---------------------------------------------------------------- DTOs
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct OtomiRow {
    pub code: String,
    pub estado: &'static str,
    pub titulo: String,
    pub rj: String,
    pub codigo: String,
    pub url: String,
    pub has_cover: bool,
    pub avisos: Vec<String>,
    pub duplicado_por: Option<String>,
    pub confirmar: Vec<String>,
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct OtomiProgress {
    pub done: usize,
    pub total: usize,
    pub code: String,
    pub row: Option<OtomiRow>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct OtomiPreview {
    #[serde(flatten)]
    pub row: OtomiRow,
    pub slug: String,
    pub descripcion: String,
    pub cover_data_url: Option<String>,
    pub paths: Vec<String>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct OtomiAddResult {
    pub code: String,
    pub ok: bool,
    pub game_id: Option<i64>,
    pub error: Option<String>,
}

impl Lookup {
    pub fn row(&self) -> OtomiRow {
        OtomiRow {
            code: self.code.clone(),
            estado: self.estado,
            titulo: self.titulo.clone(),
            rj: self.rj.clone(),
            codigo: self.codigo.clone(),
            url: self.url.clone(),
            has_cover: self.cover.is_some(),
            avisos: self.avisos.clone(),
            duplicado_por: self.duplicado_por.clone(),
            confirmar: self.confirmar.clone(),
            error: self.error.clone(),
        }
    }

    pub fn preview(&self, paths: Vec<String>) -> OtomiPreview {
        OtomiPreview {
            row: self.row(),
            slug: self.slug.clone(),
            descripcion: self.descripcion.clone(),
            cover_data_url: self.cover.as_ref().map(|c| {
                format!(
                    "data:image/webp;base64,{}",
                    base64::engine::general_purpose::STANDARD.encode(c)
                )
            }),
            paths,
        }
    }
}

// ---------------------------------------------------------------- alta
/// Inserta un juego `encontrado` (transacción propia, duplicados vueltos a comprobar dentro).
/// Nunca modifica filas existentes; estado y puntuación quedan con el DEFAULT del esquema.
pub fn insert(
    conn: &Connection,
    l: &Lookup,
    ruta: &str,
    confirmed: bool,
) -> Result<GameDetail, AppError> {
    let titulo = write::check_text("El título", &l.titulo, true, 1, 300)?;
    let descripcion = write::check_text("La descripción", &l.descripcion, true, 0, 20_000)?;
    let ruta = write::check_text("La ruta", ruta, true, 1, 4_000)?;
    if l.estado != "encontrado"
        || !rx!(r"^OT-(RJ\d{6}|RJ\d{8}|[A-Za-z0-9]{6,12})$").is_match(&l.codigo)
    {
        return Err(bad("datos incompletos o juego no encontrado"));
    }
    write::in_tx(conn, || {
        // la app o el editor pudieron agregarlo desde la consulta
        let d = check_dups(conn, l)?;
        if let Some(b) = d.bloqueo {
            return Err(AppError::DuplicateCode(format!(
                "Este juego ya existe en tu biblioteca: {b}."
            )));
        }
        if !d.confirmar.is_empty() && !confirmed {
            return Err(bad(format!(
                "Posible duplicado, confirma que es distinto: {}",
                d.confirmar.join("; ")
            )));
        }
        conn.execute(
            "INSERT INTO juegos (titulo, descripcion, imagen, codigo, ruta, pagina, idioma, tipo) \
             VALUES (?, ?, ?, ?, ?, 'Otome', 'Japonés', 'Otro')",
            params![titulo, descripcion, l.cover, l.codigo, ruta],
        )?;
        let id = conn.last_insert_rowid();
        // con la grafía de la biblioteca, save_tags reutiliza un tag «otomi» existente
        let (ex, nu) = clasificar_tags(conn, &["otomi".to_string()])?;
        write::save_tags(conn, id, &[ex, nu].concat())?;
        repo::get_game(conn, id)
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::cell::{Cell, RefCell};

    const SCHEMA: &str = include_str!("../tests/fixtures/schema.sql");

    fn db(seed: &str) -> Connection {
        let c = Connection::open_in_memory().unwrap();
        c.execute_batch(SCHEMA).unwrap();
        c.execute_batch(seed).unwrap();
        c
    }

    fn png() -> Vec<u8> {
        let img = image::RgbImage::from_pixel(8, 8, image::Rgb([200, 10, 10]));
        let mut c = std::io::Cursor::new(Vec::new());
        image::DynamicImage::ImageRgb8(img)
            .write_to(&mut c, image::ImageFormat::Png)
            .unwrap();
        c.into_inner()
    }

    const PANEL: &str = "<p>Linea uno<br>Linea &amp; dos</p><p>  Segundo  </p><ul class=\"wp-block-list\"><li>Title: X</li></ul>";

    fn post(
        id: u64,
        code: &str,
        title: &str,
        slug: &str,
        panel: Option<&str>,
        media: u64,
    ) -> Value {
        let panel = panel.map_or(String::new(), |p| {
            format!("<div class=\"x\" id=\"tab-info-about-content\">{p}</div>")
        });
        json!({"id": id, "slug": slug, "link": format!("https://otomi-games.com/{slug}/"),
            "title": {"rendered": title}, "featured_media": media,
            "content": {"rendered": format!("<a href=\"https://x/otomi-games.com_{code}.rar\">dl</a>{panel}")}})
    }

    fn buena() -> Value {
        post(
            1,
            "GQVEG85NA",
            "&#12456;ロ &amp; Test [RJ01435532] [Reborn]",
            "x",
            Some(PANEL),
            7,
        )
    }

    /// Ejecuta `lookup` con una red falsa; devuelve el resultado y las URL pedidas.
    fn run(
        conn: &Connection,
        code: &str,
        posts: Value,
        src: &str,
        img: Vec<u8>,
    ) -> (Lookup, Vec<String>) {
        let calls = RefCell::new(vec![]);
        let l = lookup(
            code,
            |u: &str, _| {
                calls.borrow_mut().push(u.to_string());
                if u.contains("/posts?") {
                    Ok(posts.to_string().into_bytes())
                } else if u.contains("/media/") {
                    Ok(json!({"source_url": src, "mime_type": "image/webp"})
                        .to_string()
                        .into_bytes())
                } else {
                    Ok(img.clone())
                }
            },
            |l| check_dups(conn, l),
        );
        (l, calls.into_inner())
    }

    const IMG: &str = "https://otomi-games.com/wp-content/uploads/2026/03/a.webp";

    fn contar(c: &Connection) -> (i64, i64, i64) {
        let n = |t: &str| {
            c.query_row(&format!("SELECT count(*) FROM {t}"), [], |r| r.get(0))
                .unwrap()
        };
        (n("juegos"), n("tags"), n("juego_tags"))
    }

    #[test]
    fn nombres() {
        assert_eq!(
            code_from_name("otomi-games.com_GQVEG85NA").as_deref(),
            Some("GQVEG85NA")
        );
        assert_eq!(
            code_from_name("OTOMI-GAMES.COM_1v8yomzrc").as_deref(),
            Some("1V8YOMZRC")
        );
        for malo in [
            "otomi-games.com_ABC",
            "otomi-games.com_ABCDEFGHIJKLM",
            "otomi-games.com_AB-CDEFG",
            "otomi-games.com",
            "otro_GQVEG85NA",
        ] {
            assert_eq!(code_from_name(malo), None, "{malo}");
        }
    }

    #[test]
    fn escaneo() {
        let root = std::env::temp_dir().join(format!("otomi_test_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let sub = root.join("a").join("b");
        std::fs::create_dir_all(&sub).unwrap();
        std::fs::create_dir_all(root.join("vacia")).unwrap();
        std::fs::create_dir_all(root.join("otomi-games.com_FOLDER123")).unwrap();
        for f in [
            "otomi-games.com_GQVEG85NA.rar",
            "a/otomi-games.com_GQVEG85NA.zip",
            "a/b/otomi-games.com_1V8YOMZRC.7z",
            "a/b/otomi-games.com_ABC.rar",
            "a/b/otomi-games.com_SINDB1234.rar",
            "a/b/juego_normal.rar",
        ] {
            std::fs::write(root.join(f), b"x").unwrap();
        }
        let raw = crate::importer::scan_tree_by(
            &root,
            &AtomicBool::new(false),
            &mut |_| {},
            empieza_otomi,
        )
        .unwrap();
        let c = db("INSERT INTO juegos(titulo,codigo,ruta) VALUES ('A','OT-1V8YOMZRC',''),('B','','D:\\x\\Otomi-Games.com_SINDB1234.rar')");
        let s = build_scan(&c, raw).unwrap();
        let _ = std::fs::remove_dir_all(&root);
        let codes: Vec<_> = s
            .items
            .iter()
            .map(|i| (i.code.as_str(), i.paths.len(), i.existing.is_some()))
            .collect();
        assert_eq!(
            codes,
            [
                ("1V8YOMZRC", 1, true),
                ("FOLDER123", 1, false),
                ("GQVEG85NA", 2, false),
                ("SINDB1234", 1, true)
            ]
        );
        assert!(s.items[0].existing.as_ref().unwrap().contains("código"));
        assert!(s.items[3].existing.as_ref().unwrap().contains("ruta"));
        assert_eq!(s.invalid.len(), 1);
        assert!(s.invalid[0].ends_with("otomi-games.com_ABC.rar"));
        assert!(!s.cancelled && !s.truncated);
        // un código que es prefijo de otro registrado no cuenta como duplicado
        let c = db(
            "INSERT INTO juegos(titulo,ruta) VALUES ('C','E:/y/otomi-games.com_GQVEG85NAX.zip')",
        );
        assert!(local_dup(&c, "GQVEG85NA").unwrap().is_none());
        assert!(local_dup(&c, "GQVEG85NAX").unwrap().is_some());
    }

    #[test]
    fn consulta_valida_e_insercion() {
        let c = db("");
        let (l, calls) = run(&c, "GQVEG85NA", json!([buena()]), IMG, png());
        assert_eq!(l.estado, "encontrado", "{:?}", l.error);
        assert_eq!(
            (l.rj.as_str(), l.codigo.as_str()),
            ("RJ01435532", "OT-RJ01435532")
        );
        assert_eq!(l.titulo, "エロ & Test");
        assert_eq!(l.descripcion, "Linea uno\nLinea & dos\n\nSegundo");
        assert!(l.cover.is_some() && l.avisos.is_empty());
        assert!(
            calls[0].starts_with(&format!("{SITE}/posts?search=GQVEG85NA&")) && calls.len() == 3
        );
        assert!(l
            .preview(vec![])
            .cover_data_url
            .unwrap()
            .starts_with("data:image/webp;base64,"));

        let g = insert(&c, &l, "D:\\x\\otomi-games.com_GQVEG85NA.rar", false).unwrap();
        let s = &g.summary;
        assert_eq!(
            (
                s.codigo.as_str(),
                s.pagina.as_str(),
                s.idioma.as_str(),
                s.tipo.as_str()
            ),
            ("OT-RJ01435532", "Otome", "Japonés", "Otro")
        );
        assert_eq!(
            (s.estado.as_str(), s.puntuacion, s.has_cover),
            ("Sin empezar", 0.0, true)
        );
        assert_eq!(g.tags, ["otomi"]);
        // segunda vez: bloqueado por código y por ruta
        assert!(matches!(
            insert(&c, &l, "x", true),
            Err(AppError::DuplicateCode(_))
        ));
        assert_eq!(contar(&c), (1, 1, 1));
        let (l2, _) = run(&c, "GQVEG85NA", json!([buena()]), IMG, png());
        assert_eq!(l2.estado, "duplicado");
        assert!(l2.cover.is_none() && l2.duplicado_por.unwrap().contains("ruta"));
    }

    #[test]
    fn busquedas_sin_resultado() {
        let c = db("");
        assert_eq!(
            run(&c, "GQVEG85NA", json!([]), IMG, vec![]).0.estado,
            "no_encontrado"
        );
        // la búsqueda difusa devuelve un post que no enlaza este archivo (ni uno de código más largo)
        let otro = post(2, "GQVEG85NAX", "Otro [RJ01000001]", "y", Some(PANEL), 0);
        assert_eq!(
            run(&c, "GQVEG85NA", json!([otro]), IMG, vec![]).0.estado,
            "no_encontrado"
        );
        let dos = json!([
            buena(),
            post(2, "gqveg85na", "Otro [RJ01000001]", "y", Some(PANEL), 0),
            buena()
        ]);
        let (l, _) = run(&c, "GQVEG85NA", dos, IMG, vec![]);
        assert_eq!(l.estado, "dudoso");
        assert!(l.titulo.is_empty() && l.avisos[0].contains("2 publicaciones"));
        // RJ del título distinto al del slug
        let r = post(
            1,
            "GQVEG85NA",
            "T [RJ01435532]",
            "rj01435533",
            Some(PANEL),
            0,
        );
        assert_eq!(
            run(&c, "GQVEG85NA", json!([r]), IMG, vec![]).0.estado,
            "dudoso"
        );
        // slug RJ igual al del título y sin RJ en el título
        let r = post(1, "GQVEG85NA", "T [Studio]", "rj01435533", Some(PANEL), 0);
        assert_eq!(
            run(&c, "GQVEG85NA", json!([r]), IMG, vec![]).0.codigo,
            "OT-RJ01435533"
        );
        let sin = post(1, "GQVEG85NA", "T [Studio]", "x", Some(PANEL), 0);
        assert_eq!(
            run(&c, "gqveg85na", json!([sin]), IMG, vec![]).0.codigo,
            "OT-GQVEG85NA"
        );
        assert_eq!(
            run(&c, "mal;code", json!([]), IMG, vec![]).0.estado,
            "error"
        );
    }

    #[test]
    fn red_reintentos_y_bloqueo() {
        let c = db("");
        let n = Cell::new(0);
        let l = lookup(
            "GQVEG85NA",
            |_, _| {
                n.set(n.get() + 1);
                Err(bad("conexión: caída"))
            },
            |l| check_dups(&c, l),
        );
        assert_eq!((l.estado, n.get(), l.bloqueado), ("error", 3, false));
        n.set(0);
        let l = lookup(
            "GQVEG85NA",
            |_, _| {
                n.set(n.get() + 1);
                Err(bad("HTTP 404"))
            },
            |l| check_dups(&c, l),
        );
        assert_eq!((l.estado, n.get()), ("error", 1));
        n.set(0);
        let l = lookup(
            "GQVEG85NA",
            |_, _| {
                n.set(n.get() + 1);
                Err(bad(
                    "el sitio bloqueó la solicitud (HTTP 429); inténtalo más tarde",
                ))
            },
            |l| check_dups(&c, l),
        );
        assert_eq!((l.estado, n.get(), l.bloqueado), ("error", 1, true));
        // el lote se detiene tras el bloqueo
        let codes: Vec<String> = ["AAAAAA", "BBBBBB", "CCCCCC"].map(String::from).to_vec();
        let vistos = RefCell::new(vec![]);
        batch(
            &codes,
            &AtomicBool::new(false),
            Duration::ZERO,
            |c| Lookup {
                code: c.into(),
                estado: "error",
                bloqueado: c == "BBBBBB",
                ..Default::default()
            },
            |c, _| vistos.borrow_mut().push(c.to_string()),
        );
        assert_eq!(*vistos.borrow(), ["AAAAAA", "BBBBBB"]);
        // cancelado de antemano: no consulta nada
        vistos.borrow_mut().clear();
        batch(
            &codes,
            &AtomicBool::new(true),
            Duration::ZERO,
            |_| unreachable!(),
            |c, _| vistos.borrow_mut().push(c.into()),
        );
        assert!(vistos.borrow().is_empty());
    }

    #[test]
    fn html_cambiado_e_imagenes() {
        let c = db("");
        let sin_panel = post(1, "GQVEG85NA", "T [RJ01435532]", "x", None, 0);
        let (l, _) = run(&c, "GQVEG85NA", json!([sin_panel]), IMG, vec![]);
        assert_eq!(l.estado, "encontrado");
        assert!(
            l.descripcion.is_empty()
                && l.avisos
                    .iter()
                    .any(|a| a.contains("estructura no reconocida"))
                && l.avisos.iter().any(|a| a.contains("no tiene portada"))
        );
        // insertar sin descripción es válido
        assert_eq!(
            insert(&c, &l, "r", false).unwrap().summary.codigo,
            "OT-RJ01435532"
        );
        let con =
            |p: Value, src: &str, img: Vec<u8>| run(&db(""), "GQVEG85NA", json!([p]), src, img).0;
        let b = buena();
        let avif = con(b.clone(), "https://otomi-games.com/a.AVIF?x=1", vec![]);
        assert!(avif.cover.is_none() && avif.avisos == [AVISO_AVIF]);
        let fuera = con(b.clone(), "https://evil.com/a.webp", png());
        assert!(fuera.cover.is_none() && fuera.avisos[0].contains("portada"));
        assert!(con(b.clone(), "http://otomi-games.com/a.webp", png())
            .cover
            .is_none());
        assert!(con(b.clone(), "https://cdn.otomi-games.com/a.webp", png())
            .cover
            .is_some());
        assert!(
            con(b.clone(), "https://otomi-games.com.evil.com/a.webp", png())
                .cover
                .is_none()
        );
        let mala = con(b, IMG, b"no es imagen".to_vec());
        assert!(
            mala.cover.is_none()
                && mala.estado == "encontrado"
                && mala.avisos[0].contains("sin imagen")
        );
    }

    #[test]
    fn duplicados_rj_y_confirmacion() {
        // mismo RJ ya como OT-: bloquea, sin descargar portada
        let c = db("INSERT INTO juegos(titulo,codigo) VALUES ('Otro nombre','ot_rj01435532')");
        let (l, calls) = run(&c, "GQVEG85NA", json!([buena()]), IMG, png());
        assert_eq!(l.estado, "duplicado");
        assert!(l.duplicado_por.unwrap().contains("RJ RJ01435532") && calls.len() == 1);
        // RJ pelado también bloquea
        let c2 = db("INSERT INTO juegos(titulo,codigo) VALUES ('X','RJ01435532')");
        assert_eq!(
            run(&c2, "GQVEG85NA", json!([buena()]), IMG, png()).0.estado,
            "duplicado"
        );
        // RY-RJ: pide confirmar y no inserta sin ella
        let c3 = db("INSERT INTO juegos(titulo,codigo) VALUES ('Version inglesa','RY-RJ01435532')");
        let (l, _) = run(&c3, "GQVEG85NA", json!([buena()]), IMG, png());
        assert_eq!(l.estado, "encontrado");
        assert!(l.confirmar[0].contains("Ryuugames"));
        assert!(matches!(
            insert(&c3, &l, "r", false),
            Err(AppError::InvalidInput(_))
        ));
        assert_eq!(contar(&c3).0, 1);
        insert(&c3, &l, "r", true).unwrap();
        assert_eq!(contar(&c3).0, 2);
        // mismo título (sin RJ en el sitio)
        let c4 = db("INSERT INTO juegos(titulo,codigo) VALUES ('Mi Juego','X')");
        let p = post(1, "GQVEG85NA", "Mi juego! [Studio]", "x", Some(PANEL), 0);
        let (l, _) = run(&c4, "GQVEG85NA", json!([p]), IMG, vec![]);
        assert!(l.confirmar[0].contains("mismo título") && l.codigo == "OT-GQVEG85NA");
    }

    #[test]
    fn insercion_revierte_y_valida() {
        let c = db(
            "CREATE TRIGGER falla BEFORE INSERT ON juego_tags BEGIN SELECT RAISE(ABORT, 'no'); END",
        );
        let (l, _) = run(&c, "GQVEG85NA", json!([buena()]), IMG, png());
        assert!(insert(&c, &l, "r", false).is_err());
        assert_eq!(contar(&c), (0, 0, 0));
        let c = db("INSERT INTO tags(nombre) VALUES ('OTOMI')");
        let g = insert(&c, &l, "r", false).unwrap();
        assert_eq!((g.tags, contar(&c).1), (vec!["OTOMI".to_string()], 1)); // reutiliza la grafía existente
        let mut mal = l.clone();
        mal.codigo = "RY-RJ01435532".into();
        assert!(insert(&db(""), &mal, "r", true).is_err());
        assert!(insert(&db(""), &l, "  ", true).is_err());
        let mut nf = l.clone();
        nf.estado = "no_encontrado";
        assert!(insert(&db(""), &nf, "r", true).is_err());
    }

    /// Contra el sitio real: `cargo test otomi::tests::en_vivo -- --ignored`.
    #[test]
    #[ignore = "red"]
    fn en_vivo() {
        for (code, rj) in [("GQVEG85NA", "RJ01492091"), ("1V8YOMZRC", "RJ01435532")] {
            let l = lookup(code, http_get, |_| Ok(DupInfo::default()));
            assert_eq!((l.estado, l.rj.as_str()), ("encontrado", rj), "{l:?}");
            assert!(
                l.cover.is_some() && !l.descripcion.is_empty(),
                "{:?}",
                l.avisos
            );
            println!(
                "{code}: {} | {} | {:?}",
                l.titulo,
                l.descripcion.chars().take(80).collect::<String>(),
                l.avisos
            );
        }
        let l = lookup("1V8Y0MZRC", http_get, |_| Ok(DupInfo::default()));
        assert_eq!(l.estado, "no_encontrado");
    }
}
