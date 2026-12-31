//! Importar un juego nuevo desde la URL de una publicación de Ryuugames (ADR-023).
//! Port de `tools/ryuugames/ryuugames.py` (ADR-022): mismas reglas. Es la única red de la app y
//! solo se activa por una acción explícita del usuario; el frontend nunca hace la solicitud.
use crate::error::AppError;
use crate::models::GameDetail;
use crate::{images, repo, write};
use base64::Engine;
use regex::Regex;
use rusqlite::{params, Connection};
use serde::Serialize;
use serde_json::Value;
use std::sync::LazyLock;
use std::time::Duration;
use unicode_normalization::UnicodeNormalization;

const API: &str = "https://www.ryuugames.com/wp-json/wp/v2/posts";
const USER_AGENT: &str = "RPGMakerLibrary-metadata/1.0";
const DESC_MAX: usize = 400;
const JSON_MAX: u64 = 8 * 1024 * 1024;
const IMG_MAX: u64 = 15 * 1024 * 1024;
const NO_POST: [&str; 7] = [
    "category",
    "tag",
    "page",
    "author",
    "wp-json",
    "wp-content",
    "wp-admin",
];

macro_rules! rx {
    ($p:expr) => {{
        static R: LazyLock<Regex> = LazyLock::new(|| Regex::new($p).unwrap());
        &*R
    }};
}

fn bad(msg: impl Into<String>) -> AppError {
    AppError::InvalidInput(msg.into())
}

// ---------------------------------------------------------------- URL
/// Caracteres de formato invisibles que aparecen al copiar texto; nunca forman parte de una URL.
fn invisible(c: char) -> bool {
    matches!(c, '\u{AD}' | '\u{200B}'..='\u{200F}' | '\u{202A}'..='\u{202E}'
        | '\u{2060}'..='\u{2064}' | '\u{2066}'..='\u{2069}' | '\u{FEFF}')
}

/// La URL dentro del texto pegado: sin caracteres invisibles ni lo que la rodea (texto, emojis,
/// paréntesis, comillas, corchetes o Markdown `[x](url)`, puntuación o emojis finales). Prefiere la
/// primera de ryuugames.com; sin ninguna `http(s)://` devuelve el texto limpio para que falle igual.
pub fn url_pegada(raw: &str) -> String {
    let limpio: String = raw.chars().filter(|&c| !invisible(c)).collect();
    // un slug de Ryuugames nunca lleva estos signos, así que cortan la URL
    let corte = |c: char| c.is_whitespace() || "<>\"'`()[]{}«»“”‘’「」|".contains(c);
    let urls: Vec<String> = rx!(r"(?i)https?://")
        .find_iter(&limpio)
        .map(|m| {
            let resto = &limpio[m.start()..];
            let fin = resto[m.len()..]
                .find(corte)
                .map_or(resto.len(), |i| i + m.len());
            rx!(r"[\p{Extended_Pictographic}\x{FE0F}\x{1F3FB}-\x{1F3FF}.,;:!?…]+$")
                .replace(&resto[..fin], "")
                .into_owned()
        })
        .collect();
    urls.iter()
        .find(|u| u.to_lowercase().contains("ryuugames.com"))
        .or(urls.first())
        .map_or_else(|| limpio.trim().to_string(), String::clone)
}

/// Slug de una publicación `http(s)://[www.]ryuugames.com/<slug>/`; rechaza cualquier otra cosa.
/// Un slug con emojis o Unicode llega codificado (`%e2%99%a5`, como lo guarda WordPress) y se
/// devuelve así; solo se aceptan octetos que decodifican a caracteres no ASCII (nunca `/`, `%`…).
pub fn slug_de_url(raw: &str) -> Result<String, AppError> {
    let raw = url_pegada(raw);
    // los navegadores tratan «\» como «/»: sería otro host del que se validó
    if raw.contains('\\') {
        return Err(bad("la URL no es válida"));
    }
    let u = url::Url::parse(&raw).map_err(|_| bad("la URL no es válida"))?;
    let host = u.host_str().unwrap_or("");
    if !matches!(u.scheme(), "http" | "https")
        || !(host == "ryuugames.com" || host.ends_with(".ryuugames.com"))
    {
        return Err(bad("la URL debe ser http(s) de ryuugames.com"));
    }
    let partes: Vec<String> = u
        .path_segments()
        .map(|s| s.filter(|p| !p.is_empty()).map(str::to_lowercase).collect())
        .unwrap_or_default();
    match (partes.first(), partes.last()) {
        (Some(first), Some(last))
            if !NO_POST.contains(&first.as_str()) && partes.iter().all(|p| segmento_ok(p)) =>
        {
            Ok(last.clone())
        }
        _ => Err(bad("la URL no es la de una publicación de Ryuugames")),
    }
}

/// `[a-z0-9-]` u octetos `%xx` que forman UTF-8 válido de caracteres no ASCII y visibles.
fn segmento_ok(p: &str) -> bool {
    decodificar(p).is_some_and(|s| {
        s.chars().all(|c| {
            c.is_ascii_lowercase()
                || c.is_ascii_digit()
                || c == '-'
                || (!c.is_ascii() && !c.is_control() && !invisible(c))
        })
    })
}

/// Decodifica un segmento `[a-z0-9-]` / `%xx` (minúsculas); `None` si no lo es o no es UTF-8.
fn decodificar(p: &str) -> Option<String> {
    if !rx!(r"^(?:[a-z0-9-]|%[0-9a-f]{2})+$").is_match(p) {
        return None;
    }
    let mut bytes = Vec::with_capacity(p.len());
    let mut it = p.bytes();
    while let Some(b) = it.next() {
        bytes.push(if b == b'%' {
            // la expresión garantiza dos dígitos hexadecimales
            let hex = [it.next()?, it.next()?];
            u8::from_str_radix(std::str::from_utf8(&hex).ok()?, 16).ok()?
        } else {
            b
        });
    }
    String::from_utf8(bytes).ok()
}

// ---------------------------------------------------------------- HTML / texto
/// Decodificador mínimo de entidades (numéricas y las que usa WordPress en títulos y texto).
pub(crate) fn unescape(s: &str) -> String {
    rx!(r"&(#[xX][0-9a-fA-F]+|#\d+|[a-zA-Z]+);")
        .replace_all(s, |c: &regex::Captures| {
            let e = &c[1];
            let ch = if let Some(h) = e.strip_prefix("#x").or_else(|| e.strip_prefix("#X")) {
                u32::from_str_radix(h, 16).ok().and_then(char::from_u32)
            } else if let Some(d) = e.strip_prefix('#') {
                d.parse().ok().and_then(char::from_u32)
            } else {
                // tabla HTML5 completa, como `html.unescape` de Python (claves «eacute;»)
                return markup5ever::data::NAMED_ENTITIES
                    .get(format!("{e};").as_str())
                    .map(|&(a, b)| {
                        [a, b]
                            .iter()
                            .filter_map(|&u| char::from_u32(u))
                            .filter(|&c| c != '\0')
                            .collect()
                    })
                    .unwrap_or_else(|| c[0].to_string());
            };
            ch.map(String::from).unwrap_or_else(|| c[0].to_string())
        })
        .into_owned()
}

/// Quita [ENG] y similares, versiones «(V1.2)» y códigos «(RJ0123, RA45)».
pub fn limpiar_titulo(raw: &str) -> String {
    let t = unescape(raw);
    let t = rx!(r"\[[^\]]*\]").replace_all(&t, " ");
    let t = rx!(r"(?i)\(\s*v(?:er(?:sion)?)?\.?\s*\d[^)]*\)").replace_all(&t, " ");
    let t = rx!(r"(?i)\(\s*R[A-Z]?\d{3,}(?:\s*[,/&;-]\s*R[A-Z]?\d{3,})*\s*\)").replace_all(&t, " ");
    let t = rx!(r"\s+").replace_all(&t, " ");
    let t = t.trim_matches([' ', '-', '–', '|']);
    // solo etiquetas: no se propone título
    if rx!(r"\w").is_match(t) {
        t.to_string()
    } else {
        String::new()
    }
}

fn norm_titulo(t: &str) -> String {
    rx!(r"\W")
        .replace_all(&limpiar_titulo(t).to_lowercase(), "")
        .into_owned()
}

fn recortar(texto: &str) -> String {
    let c: Vec<char> = texto.chars().collect();
    if c.len() <= DESC_MAX {
        return texto.to_string();
    }
    let mut corte: String = c[..DESC_MAX].iter().collect();
    if c[DESC_MAX] != ' ' {
        if let Some(i) = corte.rfind(' ') {
            corte.truncate(i);
        }
    }
    corte
        .trim_end_matches([' ', ',', ';', ':', '-'])
        .to_string()
}

/// Texto entre el encabezado «DESCRIPTION» y el siguiente encabezado, imagen, enlace de descarga…
pub fn extraer_descripcion(html: &str) -> String {
    #[derive(PartialEq)]
    enum Fase {
        Antes,
        Dentro,
        Fin,
    }
    let es_titulo = |n: &str| matches!(n, "h1" | "h2" | "h3" | "h4" | "h5" | "h6" | "strong" | "b");
    let (mut fase, mut en_titulo, mut texto) = (Fase::Antes, 0u32, String::new());
    for m in rx!(r"(?s)<!--.*?-->|<(/?)([a-zA-Z][a-zA-Z0-9]*)([^>]*)>|[^<]+|<").captures_iter(html)
    {
        if fase == Fase::Fin {
            break;
        }
        match m.get(2) {
            Some(name) if &m[1] == "/" => {
                if fase == Fase::Antes && en_titulo > 0 && es_titulo(&name.as_str().to_lowercase())
                {
                    en_titulo -= 1;
                }
            }
            Some(name) => {
                let n = name.as_str().to_lowercase();
                if fase == Fase::Antes && es_titulo(&n) {
                    en_titulo += 1;
                } else if fase == Fase::Dentro {
                    // las capturas siguen a la descripción: una imagen la cierra si ya hay texto
                    let clase = rx!(r#"(?i)\bclass\s*=\s*(?:"([^"]*)"|'([^']*)')"#)
                        .captures(&m[3])
                        .map(|c| c.get(1).or(c.get(2)).map_or("", |x| x.as_str()).to_string())
                        .unwrap_or_default();
                    if matches!(
                        n.as_str(),
                        "h1" | "h2" | "h3" | "h4" | "h5" | "h6" | "script" | "iframe"
                    ) || clase.contains("ryuu-sl")
                        || (n == "img" && !texto.trim().is_empty())
                    {
                        fase = Fase::Fin;
                    } else if matches!(n.as_str(), "p" | "br" | "div" | "li") {
                        texto.push(' ');
                    }
                }
            }
            None if m[0].starts_with("<!--") || &m[0] == "<" => {}
            None => {
                let d = unescape(&m[0]);
                if fase == Fase::Antes
                    && en_titulo > 0
                    && rx!(r"(?i)^DESCRIPTION\s*:?$").is_match(d.trim())
                {
                    fase = Fase::Dentro;
                } else if fase == Fase::Dentro {
                    if rx!(r"^\s*LINK DOWNLOAD").is_match(&d) {
                        fase = Fase::Fin; // a veces es un <span>, no un encabezado
                    } else {
                        texto.push_str(&d);
                    }
                }
            }
        }
    }
    recortar(rx!(r"\s+").replace_all(&texto, " ").trim())
}

/// Portada destacada (https); si no hay, la primera imagen `wp-image-N` del contenido.
/// WordPress puede devolver la ruta con Unicode sin codificar (`…☆….jpg`) y el cliente HTTP la
/// rechaza: el crate `url` la codifica en porcentaje sin tocar lo ya codificado.
fn codificada(u: &str) -> String {
    url::Url::parse(u).map_or_else(|_| u.to_string(), String::from)
}

fn url_imagen(post: &Value) -> String {
    if let Some(ms) = post["_embedded"]["wp:featuredmedia"].as_array() {
        for m in ms {
            if let Some(u) = m["source_url"]
                .as_str()
                .filter(|u| u.starts_with("https://"))
            {
                return codificada(u);
            }
        }
    }
    let html = post["content"]["rendered"].as_str().unwrap_or("");
    for tag in rx!(r"(?i)<img\b[^>]*>").find_iter(html) {
        if rx!(r"\bwp-image-\d+").is_match(tag.as_str()) {
            if let Some(c) = rx!(r#"\bsrc=["'](https://[^"']+)["']"#).captures(tag.as_str()) {
                return codificada(&unescape(&c[1]));
            }
        }
    }
    String::new()
}

// ---------------------------------------------------------------- tags
const AVISO_AVIF: &str =
    "La portada está en formato AVIF y la app no puede convertirla: se agregará sin imagen. Búscala y ponla a mano.";
const TAGS_MAX: usize = 50; // tope de write::validate_input

/// Tags visibles de la publicación (solo taxonomía `post_tag`, no categorías); mismas reglas que
/// `extraer_tags` de tools/ryuugames: entidades, NFC, espacios colapsados, sin duplicados NOCASE.
pub fn extraer_tags(post: &Value) -> Result<Vec<String>, AppError> {
    let mut terms = post["_embedded"]["wp:term"]
        .as_array()
        .into_iter()
        .flatten()
        .flat_map(|g| g.as_array().into_iter().flatten())
        .filter(|t| t["taxonomy"] == "post_tag")
        .peekable();
    if terms.peek().is_none() && post["tags"].as_array().is_some_and(|a| !a.is_empty()) {
        return Err(bad("la publicación tiene tags pero la API no los incluyó"));
    }
    let mut vistos = std::collections::HashSet::new();
    let mut out = Vec::new();
    for t in terms {
        let n = norm_tag(&unescape(t["name"].as_str().unwrap_or("")));
        if n.is_empty() || n.contains('\0') || n.chars().count() > 100 {
            continue;
        }
        // SQLite NOCASE solo pliega ASCII: la misma clave que write::validate_input
        if vistos.insert(n.to_ascii_lowercase()) {
            out.push(n);
        }
    }
    out.truncate(TAGS_MAX);
    Ok(out)
}

/// NFC y espacios colapsados (lo mismo que `norm_tag` de tools/ryuugames).
fn norm_tag(s: &str) -> String {
    let n: String = s.nfc().collect();
    n.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// Separa los tags web en (ya en la biblioteca, con su grafía de la biblioteca; nuevos).
/// La clave ignora mayúsculas ASCII (como NOCASE), espacios y forma Unicode, también en los
/// nombres guardados por el legacy, que no normaliza: así no se crean tags equivalentes.
pub fn clasificar_tags(
    conn: &Connection,
    tags: &[String],
) -> Result<(Vec<String>, Vec<String>), AppError> {
    let clave = |s: &str| norm_tag(s).to_ascii_lowercase();
    let mut st = conn.prepare("SELECT nombre FROM tags ORDER BY id")?;
    let mut biblioteca = std::collections::HashMap::new();
    for n in st.query_map([], |r| r.get::<_, String>(0))? {
        let n = n?;
        biblioteca.entry(clave(&n)).or_insert(n);
    }
    let (mut existentes, mut nuevos) = (Vec::new(), Vec::new());
    for t in tags {
        match biblioteca.get(&clave(t)) {
            Some(n) => existentes.push(n.clone()),
            None => nuevos.push(t.clone()),
        }
    }
    Ok((existentes, nuevos))
}

// ---------------------------------------------------------------- identificador
/// Identificadores de la publicación por prioridad (ADR-028); el primero da el código `RY-<id>`:
/// 1. `RJ` + 6/8 dígitos (DLsite): el primero que aparece en slug, título y contenido.
/// 2. `RE`/`VJ`/`BJ` + 6/8 dígitos (otras secciones de DLsite): el primero, igual que el RJ.
/// 3. VNDB `vndb.org/v<n>` o `/r<n>` enlazado: el último (`v`/`r` en minúscula, como VNDB).
/// 4. Steam `store.steampowered.com/app/<id>`: un único id; varios distintos son un error.
/// 5. FANZA `d_<n>`: en el slug/título o en un enlace `dmm.co.jp/…cid=d_<n>`.
///
/// Los demás se devuelven para detectar duplicados guardados con otra plataforma. Vacío si no hay
/// ninguno: el juego se importa con el código pendiente; nunca se inventa uno.
pub fn identificar_juego(post: &Value) -> Result<Vec<(String, &'static str)>, AppError> {
    let contenido = post["content"]["rendered"].as_str().unwrap_or("");
    let cabecera = [
        post["slug"].as_str().unwrap_or("").to_string(),
        unescape(post["title"]["rendered"].as_str().unwrap_or("")),
    ];
    // sin lookaround (el crate regex no lo tiene): el código no puede ir pegado a otra letra o dígito
    let pegado = |c: Option<char>| c.is_some_and(|c| c.is_ascii_alphanumeric());
    let dlsite: Vec<String> = cabecera
        .iter()
        .map(String::as_str)
        .chain([contenido])
        .flat_map(|t| {
            rx!(r"(?i)(?:rj|re|vj|bj)(?:\d{8}|\d{6})")
                .find_iter(t)
                .filter(|m| {
                    !pegado(t[..m.start()].chars().next_back())
                        && !pegado(t[m.end()..].chars().next())
                })
                .map(|m| m.as_str().to_uppercase())
        })
        .collect();
    let mut ids: Vec<(String, &'static str)> = vec![];
    let (rj, otros): (Vec<String>, Vec<String>) =
        dlsite.into_iter().partition(|c| c.starts_with("RJ"));
    ids.extend(rj.into_iter().map(|c| (c, "RJ")));
    ids.extend(otros.into_iter().map(|c| (c, "DLsite")));
    let mut vndb: Vec<(String, &'static str)> =
        rx!(r"(?i)https?://(?:www\.)?vndb\.org/([vr])(\d{1,7})(?:[^0-9a-z]|$)")
            .captures_iter(contenido)
            .map(|c| (format!("{}{}", c[1].to_lowercase(), &c[2]), "VNDB"))
            .collect();
    vndb.reverse(); // el último enlazado tiene prioridad
    ids.extend(vndb);
    // solo enlaces a la tienda: las imágenes de steamstatic también llevan /apps/<id>/
    let mut steam: Vec<String> = rx!(r"https?://store\.steampowered\.com/app/(\d{1,10})(?:\D|$)")
        .captures_iter(contenido)
        .map(|c| c[1].to_string())
        .collect();
    steam.sort();
    steam.dedup();
    if steam.len() > 1 && ids.is_empty() {
        return Err(bad(format!(
            "varios enlaces de Steam ({}): revisa la publicación",
            steam.join(", ")
        )));
    }
    ids.extend(steam.into_iter().map(|c| (c, "Steam")));
    let fanza = cabecera
        .iter()
        .flat_map(|t| rx!(r"(?i)(?:^|[^a-z0-9_])(d_\d{3,10})(?:[^0-9]|$)").captures_iter(t))
        .chain(
            rx!(r"(?i)dmm\.co\.jp/[^\s<>]*?cid=(d_\d{3,10})(?:[^0-9]|$)").captures_iter(contenido),
        )
        .map(|c| (c[1].to_lowercase(), "FANZA"));
    ids.extend(fanza);
    let mut vistos = std::collections::HashSet::new();
    ids.retain(|(id, _)| vistos.insert(id.to_lowercase()));
    Ok(ids)
}

// ---------------------------------------------------------------- idioma y tipo
/// (idioma, tipo) para un juego nuevo según sus tags. Valores de la biblioteca, en español (ADR-025):
/// un tag de inglés (`ENG`, `English`…) → «Inglés», si no «Japonés»; `VN`/`Visual Novel` → «Visual Novel»,
/// con prioridad sobre `RPGM`/`RPG`/`RPG Maker`… → «RPG». Los tags se guardan tal cual vienen.
/// Sin tags legibles no se infiere el idioma; sin tags de tipo no se infiere el tipo.
pub fn inferir(tags: &[String], tags_leidos: bool) -> (Option<&'static str>, Option<&'static str>) {
    // clave: minúsculas ASCII sin espacios ni signos («RPG Maker MZ» → «rpgmakermz»)
    let claves: Vec<String> = tags
        .iter()
        .map(|t| {
            norm_tag(t)
                .chars()
                .filter(char::is_ascii_alphanumeric)
                .collect::<String>()
                .to_ascii_lowercase()
        })
        .collect();
    let hay = |re: &Regex| claves.iter().any(|k| re.is_match(k));
    let ingles = hay(rx!(
        r"^(en|eng|english)(translat(ed|ion)|patch|version|ver)?$"
    ));
    let idioma = tags_leidos.then_some(if ingles { "Inglés" } else { "Japonés" });
    let tipo = if hay(rx!(r"^(vn|visualnovels?)$")) {
        Some("Visual Novel")
    } else if hay(rx!(r"^rpg(m|maker)?(mv|mz|vx|vxace|xp|2000|2003)?$")) {
        Some("RPG")
    } else {
        None
    };
    (idioma, tipo)
}

// ---------------------------------------------------------------- duplicados
#[derive(Debug, Clone, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DupRow {
    pub id: i64,
    pub titulo: String,
    pub codigo: String,
    pub estado: String,
}

type Dups = (Vec<DupRow>, Vec<DupRow>, Vec<DupRow>);

/// Palabras de un título limpio, para la coincidencia aproximada.
fn palabras(t: &str) -> Vec<String> {
    let t = limpiar_titulo(t).to_lowercase();
    rx!(r"\w+")
        .find_iter(&t)
        .map(|m| m.as_str().to_string())
        .collect()
}

/// Coincidencia aproximada conservadora: ≥ 3 palabras en ambos y (uno contiene todas las palabras
/// del otro, o comparten ≥ 70 % de las palabras distintas). Títulos cortos o genéricos no cuentan.
fn parecido(a: &[String], b: &[String]) -> bool {
    use std::collections::HashSet;
    let (a, b): (HashSet<_>, HashSet<_>) = (a.iter().collect(), b.iter().collect());
    if a.len() < 3 || b.len() < 3 {
        return false;
    }
    let comunes = a.intersection(&b).count();
    comunes == a.len().min(b.len()) || comunes * 10 >= a.union(&b).count() * 7
}

/// (por código, por título exacto normalizado, parecidos). Sin código (`id_juego` vacío) no se busca
/// por código y se calculan los parecidos; con código, `parecidos` queda vacío. No lee `imagen`.
pub fn find_dups(conn: &Connection, id_juego: &str, titulo: &str) -> Result<Dups, AppError> {
    let row = |r: &rusqlite::Row| -> rusqlite::Result<DupRow> {
        let s = |i| r.get::<_, Option<String>>(i).map(Option::unwrap_or_default);
        Ok(DupRow {
            id: r.get(0)?,
            titulo: s(1)?,
            codigo: s(2)?,
            estado: s(3)?,
        })
    };
    let bare = id_juego.to_lowercase();
    // un código vacío coincidiría con todos los juegos sin código
    let por_codigo = if bare.is_empty() {
        vec![]
    } else {
        let mut st = conn.prepare(&format!(
            "SELECT id, titulo, codigo, estado FROM juegos WHERE {} IN (?1, ?2) ORDER BY id",
            write::norm_expr("codigo")
        ))?;
        let v = st
            .query_map(params![format!("ry{bare}"), bare], row)?
            .collect::<Result<Vec<_>, _>>()?;
        v
    };
    let nt = norm_titulo(titulo);
    let pt = palabras(titulo);
    let (mut por_titulo, mut parecidos) = (Vec::new(), Vec::new());
    // shortcut: coincidencias normalizadas, que SQL no expresa; se recorre sin BLOBs.
    // Títulos de menos de 4 caracteres (genéricos) se ignoran.
    if nt.chars().count() >= 4 {
        let mut st = conn.prepare("SELECT id, titulo, codigo, estado FROM juegos")?;
        for r in st.query_map([], row)? {
            let r = r?;
            if por_codigo.iter().any(|c| c.id == r.id) {
                continue;
            }
            if norm_titulo(&r.titulo) == nt {
                por_titulo.push(r);
            } else if bare.is_empty() && parecido(&pt, &palabras(&r.titulo)) {
                parecidos.push(r);
            }
        }
    }
    Ok((por_codigo, por_titulo, parecidos))
}

// ---------------------------------------------------------------- análisis
/// Resultado del análisis que queda en memoria (con la portada ya convertida) hasta agregar.
#[derive(Debug, Clone)]
pub struct Analysis {
    pub url: String,
    pub titulo: String,
    pub descripcion: String,
    pub id_juego: String,
    pub fuente: &'static str,
    /// Los otros identificadores reconocidos: solo cuentan para los duplicados por código.
    pub alternativos: Vec<String>,
    pub codigo: String,
    pub cover: Option<Vec<u8>>,
    pub aviso_imagen: Option<String>,
    pub por_codigo: Vec<DupRow>,
    pub por_titulo: Vec<DupRow>,
    pub parecidos: Vec<DupRow>,
    pub tags: Vec<String>,
    pub aviso_tags: Option<String>,
    /// Se rellenan con `clasificar_tags` (necesita la DB; `analyze` no la toca para esto).
    pub tags_existentes: Vec<String>,
    pub tags_nuevos: Vec<String>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RyuugamesPreview {
    pub token: u64,
    pub url: String,
    pub titulo: String,
    pub descripcion: String,
    pub codigo: String,
    pub fuente: &'static str,
    pub identificador: String,
    pub cover_data_url: Option<String>,
    pub aviso_imagen: Option<String>,
    pub por_codigo: Vec<DupRow>,
    pub por_titulo: Vec<DupRow>,
    pub parecidos: Vec<DupRow>,
    pub tags_encontrados: Vec<String>,
    pub tags_existentes: Vec<String>,
    pub tags_nuevos: Vec<String>,
    pub aviso_tags: Option<String>,
    pub idioma_inferido: Option<&'static str>,
    pub tipo_inferido: Option<&'static str>,
}

impl Analysis {
    /// Sin código, un título idéntico (normalizado) es el mismo juego: no se agrega.
    fn duplicado(&self) -> bool {
        !self.por_codigo.is_empty() || (self.codigo.is_empty() && !self.por_titulo.is_empty())
    }

    pub fn preview(&self, token: u64) -> RyuugamesPreview {
        RyuugamesPreview {
            token,
            url: self.url.clone(),
            titulo: self.titulo.clone(),
            descripcion: self.descripcion.clone(),
            codigo: self.codigo.clone(),
            fuente: self.fuente,
            identificador: self.id_juego.clone(),
            cover_data_url: self.cover.as_ref().map(|c| {
                format!(
                    "data:image/webp;base64,{}",
                    base64::engine::general_purpose::STANDARD.encode(c)
                )
            }),
            aviso_imagen: self.aviso_imagen.clone(),
            por_codigo: self.por_codigo.clone(),
            por_titulo: self.por_titulo.clone(),
            parecidos: self.parecidos.clone(),
            tags_encontrados: self.tags.clone(),
            tags_existentes: self.tags_existentes.clone(),
            tags_nuevos: self.tags_nuevos.clone(),
            aviso_tags: self.aviso_tags.clone(),
            idioma_inferido: inferir(&self.tags, self.aviso_tags.is_none()).0,
            tipo_inferido: inferir(&self.tags, self.aviso_tags.is_none()).1,
        }
    }
}

/// Descarga y valida la publicación; no escribe nada. `get(url, max_bytes)` hace la solicitud y
/// `dups` consulta la DB (se pasan para probar sin red y sin bloquear la conexión durante la red).
pub fn analyze(
    raw_url: &str,
    get: impl Fn(&str, u64) -> Result<Vec<u8>, AppError>,
    dups: impl Fn(&str, &str) -> Result<Dups, AppError>,
) -> Result<Analysis, AppError> {
    let slug = slug_de_url(raw_url)?;
    // la solicitud se arma con el slug validado: nunca se pide la URL del usuario
    let mut api = url::Url::parse(API).expect("constante válida");
    api.query_pairs_mut()
        // decodificado: WordPress lo vuelve a codificar y devuelve el slug guardado (`%e2%98%86`)
        .append_pair("slug", &decodificar(&slug).unwrap_or_else(|| slug.clone()))
        .append_pair("_embed", "wp:featuredmedia,wp:term")
        .append_pair(
            "_fields",
            "id,link,slug,title,content,featured_media,tags,_links,_embedded",
        );
    let posts: Value = serde_json::from_slice(&get(api.as_str(), JSON_MAX)?)
        .map_err(|_| bad("respuesta inesperada del sitio"))?;
    let post = posts.get(0).ok_or_else(|| bad("publicación inexistente"))?;
    if post["slug"].as_str() != Some(&slug) {
        return Err(bad("la API devolvió otra publicación"));
    }
    let titulo = limpiar_titulo(post["title"]["rendered"].as_str().unwrap_or(""));
    if titulo.is_empty() {
        return Err(bad("la publicación no tiene un título utilizable"));
    }
    let descripcion = extraer_descripcion(post["content"]["rendered"].as_str().unwrap_or(""));
    if descripcion.is_empty() {
        return Err(bad("sin bloque DESCRIPTION"));
    }
    let mut ids = identificar_juego(post)?.into_iter();
    let (id_juego, fuente) = ids.next().unwrap_or_default();
    let alternativos: Vec<String> = ids.map(|(id, _)| id).collect();
    let (mut por_codigo, por_titulo, parecidos) = dups(&id_juego, &titulo)?;
    sumar_alternativos(&mut por_codigo, &alternativos, &dups)?;
    // un fallo al leer los tags no bloquea una importación válida
    let (tags, aviso_tags) = match extraer_tags(post) {
        Ok(t) => (t, None),
        Err(e) => (vec![], Some(format!("No se pudieron leer los tags: {e}"))),
    };
    let mut a = Analysis {
        url: url_pegada(raw_url),
        titulo,
        descripcion,
        // sin identificador el código queda vacío (el DEFAULT del esquema) hasta asignarlo a mano
        codigo: if id_juego.is_empty() {
            String::new()
        } else {
            format!("RY-{id_juego}")
        },
        id_juego,
        fuente,
        alternativos,
        cover: None,
        aviso_imagen: None,
        por_codigo,
        por_titulo,
        parecidos,
        tags,
        aviso_tags,
        tags_existentes: vec![],
        tags_nuevos: vec![],
    };
    if a.duplicado() {
        return Ok(a); // ya existe: no se descarga la portada
    }
    let img = url_imagen(post);
    if img.is_empty() {
        a.aviso_imagen = Some("la publicación no tiene portada; se agregará sin imagen".into());
        return Ok(a);
    }
    if img
        .split(['?', '#'])
        .next()
        .unwrap_or("")
        .to_ascii_lowercase()
        .ends_with(".avif")
    {
        a.aviso_imagen = Some(AVISO_AVIF.into());
        return Ok(a); // la app no convierte AVIF: ni se descarga
    }
    let bytes = get(&img, IMG_MAX).map_err(|e| bad(format!("imagen: {e}")))?;
    // p. ej. AVIF, que la app no decodifica: el juego se agrega igual y la portada se pone a mano
    match images::process_cover(&bytes) {
        Ok(c) => a.cover = Some(c),
        Err(e) => {
            a.aviso_imagen = Some(format!(
                "la portada no se pudo convertir ({e}); se agregará sin imagen"
            ))
        }
    }
    Ok(a)
}

/// Añade a `por_codigo` los juegos guardados con otro identificador de la misma publicación
/// (p. ej. `RY-<steam>` de una importación antigua cuando ahora gana el de VNDB).
fn sumar_alternativos(
    por_codigo: &mut Vec<DupRow>,
    alternativos: &[String],
    dups: impl Fn(&str, &str) -> Result<Dups, AppError>,
) -> Result<(), AppError> {
    for alt in alternativos {
        // título vacío: solo la búsqueda por código, sin recorrer los títulos
        for d in dups(alt, "")?.0 {
            if !por_codigo.iter().any(|c| c.id == d.id) {
                por_codigo.push(d);
            }
        }
    }
    Ok(())
}

/// GET con límites; 403/429/503 y los desafíos anti-bot se informan sin reintentar ni eludir.
pub fn http_get(url: &str, max: u64) -> Result<Vec<u8>, AppError> {
    get_with(url, max, true)
}

/// Como `http_get`; sin `redirects` una respuesta 3xx es un error (para no salir del sitio validado).
pub(crate) fn get_with(url: &str, max: u64, redirects: bool) -> Result<Vec<u8>, AppError> {
    let mut cfg = ureq::Agent::config_builder();
    if !redirects {
        cfg = cfg.max_redirects(0);
    }
    let agent: ureq::Agent = cfg
        .timeout_global(Some(Duration::from_secs(20)))
        .user_agent(USER_AGENT)
        .https_only(true)
        .http_status_as_error(false)
        .build()
        .into();
    let net = |e: ureq::Error| bad(format!("conexión: {e}"));
    let resp = agent.get(url).call().map_err(net)?;
    let status = resp.status().as_u16();
    if matches!(status, 403 | 429 | 503) {
        return Err(bad(format!(
            "el sitio bloqueó la solicitud (HTTP {status}); inténtalo más tarde"
        )));
    }
    if !redirects && (300..400).contains(&status) {
        return Err(bad(format!(
            "HTTP {status}: redirección fuera de lo esperado"
        )));
    }
    if status >= 400 {
        return Err(bad(format!("HTTP {status}")));
    }
    let data = resp
        .into_body()
        .with_config()
        .limit(max)
        .read_to_vec()
        .map_err(net)?;
    let head = String::from_utf8_lossy(&data[..data.len().min(4096)]).to_lowercase();
    if head.contains("just a moment") && head.contains("<html") {
        return Err(bad("el sitio bloqueó la solicitud (desafío anti-bot)"));
    }
    Ok(data)
}

// ---------------------------------------------------------------- alta
/// Vuelve a comprobar los duplicados bajo `BEGIN IMMEDIATE` e inserta una sola fila; el resto de
/// columnas conserva el DEFAULT del esquema. Los triggers existentes mantienen el índice de búsqueda.
pub fn insert(
    conn: &Connection,
    a: &Analysis,
    confirm_title: bool,
    idioma: &str,
    tipo: &str,
) -> Result<GameDetail, AppError> {
    let idioma = write::check_text("El idioma", idioma, true, 1, 50)?;
    let tipo = write::check_text("El tipo", tipo, true, 1, 50)?;
    let titulo = write::check_text("El título", &a.titulo, true, 1, 300)?;
    let descripcion = write::check_text("La descripción", &a.descripcion, true, 1, 20_000)?;
    let codigo_ok = a.codigo.is_empty()
        || rx!(r"^RY-((?:RJ|RE|VJ|BJ)(?:\d{6}|\d{8})|[vr]\d{1,7}|d_\d{3,10}|\d{1,10})$")
            .is_match(&a.codigo);
    if !codigo_ok || a.codigo.is_empty() != a.id_juego.is_empty() || a.duplicado() {
        return Err(bad("datos incompletos o duplicado"));
    }
    write::in_tx(conn, || {
        // la app o el editor pudieron agregarlo desde el análisis
        let (mut por_codigo, por_titulo, parecidos) = find_dups(conn, &a.id_juego, &titulo)?;
        sumar_alternativos(&mut por_codigo, &a.alternativos, |id, t| {
            find_dups(conn, id, t)
        })?;
        // sin código, el título idéntico cuenta como el mismo juego
        let mismo = if a.codigo.is_empty() {
            &por_titulo
        } else {
            &por_codigo
        };
        if let Some(d) = mismo.first() {
            return Err(AppError::DuplicateCode(format!(
                "Este juego ya existe en tu biblioteca: id {} «{}» ({}).",
                d.id, d.titulo, d.codigo
            )));
        }
        let dudosos = if a.codigo.is_empty() {
            &parecidos
        } else {
            &por_titulo
        };
        if !dudosos.is_empty() && !confirm_title {
            return Err(bad(
                "Posible duplicado por título: confirma que es un juego distinto.",
            ));
        }
        conn.execute(
            "INSERT INTO juegos (titulo, descripcion, imagen, codigo, pagina, tipo, idioma) \
             VALUES (?, ?, ?, ?, 'ryuugames', ?, ?)",
            params![titulo, descripcion, a.cover, a.codigo, tipo, idioma],
        )?;
        let id = conn.last_insert_rowid();
        // con la grafía de la biblioteca, save_tags reutiliza el tag existente; si algo falla, se revierte todo
        let (existentes, nuevos) = clasificar_tags(conn, &a.tags)?;
        write::save_tags(conn, id, &[existentes, nuevos].concat())?;
        repo::get_game(conn, id)
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const SCHEMA: &str = include_str!("../tests/fixtures/schema.sql");

    fn db(seed: &str) -> Connection {
        let c = Connection::open_in_memory().unwrap();
        c.execute_batch(SCHEMA).unwrap();
        c.execute_batch(seed).unwrap();
        c
    }

    /// Mismo HTML que `post()` de tools/ryuugames/test_ryuugames.py.
    fn contenido(desc: &str, extra: &str) -> String {
        format!(
            "<p>Original Title : algo</p><h4 class=\"ryuuline\">DESCRIPTION</h4><p>{desc}</p>\
             <p><img src=\"https://img.example/shot.jpg\"></p>{extra}\
             <h4 class=\"ryuuline\">LINK DOWNLOAD ( 1 MB )</h4><script>var x=1;</script>"
        )
    }

    fn post(slug: &str, titulo: &str, desc: &str, extra: &str, img: Option<&str>) -> Value {
        let mut p = json!({"id": 1, "slug": slug, "title": {"rendered": titulo},
            "content": {"rendered": contenido(desc, extra)}});
        if let Some(i) = img {
            p["_embedded"] = json!({"wp:featuredmedia": [{"source_url": i}]});
        }
        p
    }

    fn png() -> Vec<u8> {
        let img = image::RgbImage::from_pixel(8, 8, image::Rgb([200, 10, 10]));
        let mut c = std::io::Cursor::new(Vec::new());
        image::DynamicImage::ImageRgb8(img)
            .write_to(&mut c, image::ImageFormat::Png)
            .unwrap();
        c.into_inner()
    }

    /// Ejecuta `analyze` con una «red» falsa: la API devuelve `p`, la imagen `img`.
    fn run(
        conn: &Connection,
        url: &str,
        p: &Value,
        img: Vec<u8>,
        calls: &std::cell::RefCell<Vec<String>>,
    ) -> Result<Analysis, AppError> {
        let get = |u: &str, _: u64| {
            calls.borrow_mut().push(u.to_string());
            if u.starts_with(API) {
                Ok(json!([p]).to_string().into_bytes())
            } else {
                Ok(img.clone())
            }
        };
        analyze(url, get, |id: &str, t: &str| find_dups(conn, id, t))
    }

    #[test]
    fn slugs() {
        assert_eq!(
            slug_de_url("https://www.ryuugames.com/x-rj01234567/").unwrap(),
            "x-rj01234567"
        );
        assert_eq!(slug_de_url("http://ryuugames.com/X/").unwrap(), "x");
        for malo in [
            "https://evilryuugames.com/x/",
            "https://ryuugames.com.evil.com/x/",
            "https://ryuugames.com@evil.com/x/",
            "https://evil.com\\@www.ryuugames.com/x/",
            "https://evil.com@ryuugames.com.evil.com/x/",
            "ftp://www.ryuugames.com/x/",
            "https://www.ryuugames.com/",
            "https://www.ryuugames.com",
            "https://www.ryuugames.com/category/x/",
            "https://www.ryuugames.com/tag/x/",
            "https://www.ryuugames.com/wp-json/x",
            "https://www.ryuugames.com/x%2Fy/",
            "https://www.ryuugames.com/x%20y/",
            "https://www.ryuugames.com/x%25y/",
            "https://www.ryuugames.com/x%e2%98/", // UTF-8 cortado
            "https://www.ryuugames.com/x%c2%85y/", // carácter de control
            "https://www.ryuugames.com/x_y/",
            "texto sin enlace",
            "(https://www.ryuugames.com/)",
            "🔥 https://evil.com/eng-x-rj01234567/ 🔥",
            "",
        ] {
            assert!(slug_de_url(malo).is_err(), "{malo}");
        }
    }

    #[test]
    fn slugs_unicode_y_texto_pegado() {
        // slugs reales de la API (2026-12-30): emojis/símbolos codificados como los guarda WordPress
        let real = "idol%e2%98%86gyaku-rape-tenshi-tachi-no-omocha-ni-natta-ore-rj171936";
        for bueno in [
            format!("https://www.ryuugames.com/{real}/"),
            format!("https://www.ryuugames.com/{}/", real.to_uppercase()),
            "https://www.ryuugames.com/idol☆gyaku-rape-tenshi-tachi-no-omocha-ni-natta-ore-rj171936/".into(),
        ] {
            assert_eq!(slug_de_url(&bueno).unwrap(), real, "{bueno}");
        }
        let u = "https://www.ryuugames.com/eng-x-rj01234567/";
        for pegado in [
            format!("({u})"),
            format!("\"{u}\""),
            format!("«{u}»"),
            format!("[{u}]"),
            format!("[enlace]({u})"),
            format!("[{u}]({u})"),
            format!("<{u}>"),
            format!("{u}."),
            format!("{u}),"),
            format!("Descarga 👉{u}🔥🔥"),
            format!("🎮 Juego: {u} ✨"),
            format!("\u{FEFF}\u{200B}{u}\u{200B}\n"),
            "ht\u{200B}tps://www.ryuugames.com/eng-x-\u{200D}rj01234567/".into(),
            format!("VNDB: https://vndb.org/v1 – {u}"),
            "  https://www.ryuugames.com/eng-x-rj01234567  ".into(),
        ] {
            assert_eq!(
                slug_de_url(&pegado).unwrap(),
                "eng-x-rj01234567",
                "{pegado:?}"
            );
        }
        assert_eq!(url_pegada(&format!("Mira: ({u}) 💕")), u);
        // portada con Unicode sin codificar (real): se codifica; lo ya codificado no cambia
        assert_eq!(
            codificada("https://www.ryuugames.com/wp-content/uploads/idol☆gyaku.jpg"),
            "https://www.ryuugames.com/wp-content/uploads/idol%E2%98%86gyaku.jpg"
        );
        let hecha = "https://www.ryuugames.com/wp-content/uploads/idol%E2%98%86g.jpg";
        assert_eq!(codificada(hecha), hecha);
        // un espacio termina la URL: lo que sigue es texto (la API confirma después el slug)
        assert_eq!(
            url_pegada("https://www.ryuugames.com/x y/"),
            "https://www.ryuugames.com/x"
        );
        // un emoji dentro del slug es parte de la URL, no texto que la rodea
        assert_eq!(
            slug_de_url("https://www.ryuugames.com/a-💕-b/").unwrap(),
            "a-%f0%9f%92%95-b"
        );
    }

    #[test]
    fn titulos() {
        assert_eq!(
            limpiar_titulo("[ENG] Juego &amp; Co (V1.2) (V26.08.15) (RJ01000001)"),
            "Juego & Co"
        );
        assert_eq!(
            limpiar_titulo("[ENG] Kameko: Cosplay Love Story (V26.11.30) Uncensored"),
            "Kameko: Cosplay Love Story Uncensored"
        );
        assert_eq!(limpiar_titulo("Dos (RJ0123, RA45678)"), "Dos");
        assert_eq!(limpiar_titulo("[ENG] - (V1.0)"), "");
        assert_eq!(
            norm_titulo("[ENG] Mi Título, bueno! (V1.0)"),
            "mitítulobueno"
        );
    }

    #[test]
    fn descripcion() {
        let h = contenido("Primera &#8216;historia&#8217;.<br />Segunda línea.", "");
        assert_eq!(
            extraer_descripcion(&h),
            "Primera ‘historia’. Segunda línea."
        );
        assert_eq!(extraer_descripcion("<p>sin bloque</p>"), "");
        let largo = contenido(&"palabra ".repeat(100), "");
        let d = extraer_descripcion(&largo);
        assert!(d.chars().count() <= DESC_MAX && d.ends_with("palabra"));
        let con_captura = "<h4>DESCRIPTION</h4><p>Texto.</p><p class=\"ryuu-sl\">no</p>";
        assert_eq!(extraer_descripcion(con_captura), "Texto.");
    }

    #[test]
    fn identificador() {
        let tienda = "<a href=\"https://store.steampowered.com/app/4135050/\">Steam</a>";
        let estatica = "<img src=\"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/4135050/x.jpg\">";
        let p = |slug: &str, extra: &str| {
            post(
                slug,
                "[ENG] Kameko (V26.11.30) Uncensored",
                "d",
                extra,
                None,
            )
        };
        let primero = |post: &Value| identificar_juego(post).unwrap().first().cloned();
        assert_eq!(
            primero(&p("a-rj01234567", "")),
            Some(("RJ01234567".into(), "RJ"))
        );
        assert_eq!(
            primero(&p("a-rj395613", "")),
            Some(("RJ395613".into(), "RJ"))
        );
        assert_eq!(
            primero(&p("eng-kameko", &format!("{estatica}{tienda}{tienda}"))),
            Some(("4135050".into(), "Steam"))
        );
        // el RJ tiene prioridad sobre Steam, que queda como alternativo para los duplicados
        assert_eq!(
            identificar_juego(&p("a-rj01234567", tienda)).unwrap(),
            [("RJ01234567".into(), "RJ"), ("4135050".into(), "Steam")]
        );
        let dos = format!("{tienda}<a href=\"http://store.steampowered.com/app/99/\">x</a>");
        assert!(identificar_juego(&p("eng-kameko", &dos))
            .unwrap_err()
            .to_string()
            .contains("varios enlaces de Steam"));
        // con un identificador de más prioridad, varios Steam ya no bloquean
        assert_eq!(primero(&p("a-rj01234567", &dos)).unwrap().0, "RJ01234567");
        let largo = "<a href=\"https://store.steampowered.com/app/12345678901/\">x</a>";
        assert!(identificar_juego(&p("eng-kameko", largo))
            .unwrap()
            .is_empty()); // 11 dígitos: no es un id
        assert!(identificar_juego(&p("eng-kameko", estatica))
            .unwrap()
            .is_empty());
        // sin ninguna URL ni código: vacío (código pendiente), nunca inventado
        assert!(identificar_juego(&post("eng-x", "X", "d", "", None))
            .unwrap()
            .is_empty());
        assert!(
            identificar_juego(&post("a-rj123", "A (RJ123)", "d", "", None))
                .unwrap()
                .is_empty()
        );
    }

    #[test]
    fn identificador_prioridades() {
        let ids = |slug: &str, titulo: &str, extra: &str| {
            identificar_juego(&post(slug, titulo, "d", extra, None)).unwrap()
        };
        let codigo = |slug: &str, titulo: &str, extra: &str| {
            ids(slug, titulo, extra)
                .first()
                .map(|(id, _)| format!("RY-{id}"))
        };
        let vndb = |v: &str| format!("<a href=\"https://vndb.org/{v}\">https://vndb.org/{v}</a>");
        // VNDB: /v y /r; con varios, el último
        assert_eq!(codigo("eng-x", "X", &vndb("v11992")).unwrap(), "RY-v11992");
        let dos = format!("<p>VNDB: {} – {}</p>", vndb("v7001"), vndb("r174492"));
        assert_eq!(codigo("eng-x", "X", &dos).unwrap(), "RY-r174492");
        assert_eq!(
            codigo(
                "eng-x",
                "X",
                "<p>VNDB: https://vndb.org/v7001 – https://vndb.org/r174492</p>"
            )
            .unwrap(),
            "RY-r174492"
        );
        assert_eq!(
            codigo("eng-x", "X", "https://VNDB.org/V55/chars").unwrap(),
            "RY-v55"
        );
        // varios RJ en el mismo registro: siempre el primero, sin error ni concatenar
        let tres = "<p>RJ01517134/RJ01630900/RJ01730566</p>";
        assert_eq!(codigo("eng-x", "X", tres).unwrap(), "RY-RJ01517134");
        assert_eq!(
            codigo(
                "eng-3d-custom-okazu-maker-rj01517134",
                "[ENG] 3D Custom Okazu Maker",
                tres
            )
            .unwrap(),
            "RY-RJ01517134"
        );
        assert_eq!(
            codigo("a-rj01234567", "A (RJ01234568)", "").unwrap(),
            "RY-RJ01234567" // el slug va antes que el título
        );
        // RJ > DLsite > VNDB > Steam > FANZA; todos quedan como alternativos
        let todo = format!(
            "{} <a href=\"https://store.steampowered.com/app/4135050/\">S</a> \
             <a href=\"https://www.dlsite.com/pro/work/=/product_id/VJ01001234.html\">D</a> \
             <a href=\"https://www.dmm.co.jp/dc/doujin/-/detail/=/cid=d_642996/\">F</a> RJ01000001",
            vndb("v11992")
        );
        assert_eq!(
            ids("eng-x", "X", &todo),
            [
                ("RJ01000001".into(), "RJ"),
                ("VJ01001234".into(), "DLsite"),
                ("v11992".into(), "VNDB"),
                ("4135050".into(), "Steam"),
                ("d_642996".into(), "FANZA")
            ]
        );
        assert_eq!(
            codigo("eng-x", "X", &todo.replace("RJ01000001", "")).unwrap(),
            "RY-VJ01001234"
        );
        // FANZA en el slug real (2026-12-30) o en un enlace cid=
        assert_eq!(
            codigo(
                "haramase-sexkyaba-seikatsu-simulator-%e3%80%9cshakkin%e3%80%9c-d_849870",
                "X",
                ""
            )
            .unwrap(),
            "RY-d_849870"
        );
        // números y letras que no son identificadores
        for ruido in [
            "<p>Version 1.20231215, 1080p, 01517134 bytes, ID 4135050</p>",
            "<img src=\"https://img.example/wp-content/uploads/2024/05/v11992.jpg\">",
            "<p>XRJ01234567 RJ012345678 BRJ01234567 rj0123</p>",
            "<p>vndb.org/v11992 (sin esquema), https://notvndb.org/v1, https://vndb.org/c123</p>",
            "<p>cid=d_642996 fuera de dmm, idd_642996, d_12</p>",
            "<a href=\"https://store.steampowered.com/sub/12345/\">bundle</a>",
        ] {
            assert!(ids("eng-x", "X", ruido).is_empty(), "{ruido}");
        }
        // el mismo id repetido o con otra grafía cuenta una vez
        assert_eq!(ids("a-rj01000001", "A RJ01000001", "rj01000001").len(), 1);
    }

    #[test]
    fn duplicados_entre_plataformas() {
        // juegos ya guardados: uno por Steam (importación antigua) y uno VNDB en mayúscula (legacy)
        let c = db("INSERT INTO juegos(titulo,codigo) VALUES ('Viejo','RY-4135050'), ('Legacy','RY-V11992')");
        let steam = "<a href=\"https://store.steampowered.com/app/4135050/\">S</a>";
        let vndb = "<a href=\"https://vndb.org/v11992\">V</a>";
        let a = analizar_con(
            &c,
            &post("eng-nuevo", "Nuevo", "d", &format!("{vndb}{steam}"), None),
        );
        assert_eq!(a.codigo, "RY-v11992");
        assert_eq!(a.alternativos, ["4135050"]);
        assert_eq!(
            a.por_codigo.iter().map(|r| r.id).collect::<Vec<_>>(),
            [2, 1]
        );
        assert!(insert(&c, &a, true, "Inglés", "RPG").is_err());
        // solo el alternativo coincide: también es el mismo juego
        let a = analizar_con(&c, &post("eng-otro-rj01000001", "Otro", "d", steam, None));
        assert_eq!(
            (a.codigo.as_str(), a.por_codigo.len()),
            ("RY-RJ01000001", 1)
        );
        assert!(insert(&c, &a, true, "Inglés", "RPG").is_err());
        assert_eq!(contar(&c).0, 2);
        // sin coincidencias se agrega con el código de más prioridad
        let a = analizar_con(
            &c,
            &post("eng-nuevo", "Nuevo", "d", "https://vndb.org/r174492", None),
        );
        assert_eq!(
            insert(&c, &a, false, "Inglés", "RPG")
                .unwrap()
                .summary
                .codigo,
            "RY-r174492"
        );
        // y una segunda publicación que produce el mismo código ya no entra
        let b = analizar_con(
            &c,
            &post(
                "eng-nuevo-2",
                "Nuevo 2",
                "d",
                "https://vndb.org/r174492",
                None,
            ),
        );
        assert_eq!(b.por_codigo.len(), 1);
        assert!(insert(&c, &b, true, "Inglés", "RPG").is_err());
        assert_eq!(contar(&c).0, 3);
    }

    #[test]
    fn duplicados() {
        let c = db("INSERT INTO juegos(titulo,codigo) VALUES ('A','RY-RJ01000001'),('B','rj01000002'),('C','ry_RJ 01000003 '),
                    ('D','RY-4135050'),('E','4135050'),('Mi Título bueno','X')");
        let ids = |id: &str, t: &str| -> (Vec<i64>, Vec<i64>) {
            let (a, b, _) = find_dups(&c, id, t).unwrap();
            (
                a.iter().map(|r| r.id).collect(),
                b.iter().map(|r| r.id).collect(),
            )
        };
        assert_eq!(ids("RJ01000001", "x").0, [1]);
        assert_eq!(ids("RJ01000002", "x").0, [2]);
        assert_eq!(ids("RJ01000003", "x").0, [3]);
        assert_eq!(ids("4135050", "x").0, [4, 5]);
        assert_eq!(ids("RJ01999999", "x"), (vec![], vec![]));
        assert_eq!(
            ids("RJ01999999", "[ENG] Mi título, bueno! (V1.0)"),
            (vec![], vec![6])
        );
        // si coincide el código, no se repite como duplicado por título
        assert_eq!(ids("RJ01000001", "A A A A"), (vec![1], vec![]));
        c.execute("UPDATE juegos SET titulo='abc' WHERE id=6", [])
            .unwrap();
        assert_eq!(ids("RJ01999999", "ABC"), (vec![], vec![]));
        let d = find_dups(&c, "RJ01000001", "x").unwrap().0.remove(0);
        assert_eq!(
            (d.titulo.as_str(), d.codigo.as_str(), d.estado.as_str()),
            ("A", "RY-RJ01000001", "Sin empezar")
        );
    }

    #[test]
    fn analizar_e_insertar() {
        let c =
            db("INSERT INTO juegos(titulo,codigo,descripcion) VALUES ('Otro','RY-RJ01000009','x')");
        let calls = Default::default();
        let url = "https://www.ryuugames.com/eng-kameko/";
        let tienda = "<a href=\"https://store.steampowered.com/app/4135050/\">S</a>";
        let p = post(
            "eng-kameko",
            "[ENG] Kameko (V26.11.30)",
            "Una historia.",
            tienda,
            Some("https://img.example/c.png"),
        );
        let a = run(&c, url, &p, png(), &calls).unwrap();
        assert_eq!(
            (a.titulo.as_str(), a.codigo.as_str(), a.fuente),
            ("Kameko", "RY-4135050", "Steam")
        );
        assert_eq!(&a.cover.as_ref().unwrap()[..4], b"RIFF");
        assert!(a
            .preview(7)
            .cover_data_url
            .unwrap()
            .starts_with("data:image/webp;base64,"));
        // solo se pide la API construida con el slug y la imagen de la API
        let calls_v = calls.borrow().clone();
        assert!(
            calls_v[0].starts_with(&format!("{API}?slug=eng-kameko&_embed=")) && calls_v.len() == 2
        );

        let antes: Vec<_> = c
            .prepare("SELECT * FROM juegos")
            .unwrap()
            .query_map([], |r| r.get::<_, String>(1))
            .unwrap()
            .collect();
        let g = insert(&c, &a, false, "Inglés", "RPG").unwrap();
        assert_eq!(
            (
                g.summary.codigo.as_str(),
                g.summary.pagina.as_str(),
                g.summary.tipo.as_str()
            ),
            ("RY-4135050", "ryuugames", "RPG")
        );
        assert_eq!(
            (
                g.summary.estado.as_str(),
                g.summary.idioma.as_str(),
                g.summary.puntuacion
            ),
            ("Sin empezar", "Inglés", 0.0)
        );
        assert!(g.summary.has_cover);
        let n: i64 = c
            .query_row("SELECT count(*) FROM juegos", [], |r| r.get(0))
            .unwrap();
        assert_eq!(n as usize, antes.len() + 1);
        // ahora ya existe: segundo intento bajo transacción
        assert!(matches!(
            insert(&c, &a, true, "Inglés", "RPG"),
            Err(AppError::DuplicateCode(_))
        ));
        let n2: i64 = c
            .query_row("SELECT count(*) FROM juegos", [], |r| r.get(0))
            .unwrap();
        assert_eq!(n2, n);
        // duplicado por código al analizar: no se descarga la portada
        let calls2 = Default::default();
        let b = run(&c, url, &p, png(), &calls2).unwrap();
        assert_eq!(b.por_codigo.len(), 1);
        assert!(b.cover.is_none() && calls2.borrow().len() == 1);
    }

    #[test]
    fn titulo_igual_requiere_confirmar_y_errores() {
        let c = db("INSERT INTO juegos(titulo,codigo) VALUES ('Juego nuevo','OTRO')");
        let calls = Default::default();
        let url = "https://www.ryuugames.com/juego-nuevo-rj01000050/";
        let p = post(
            "juego-nuevo-rj01000050",
            "[ENG] Juego Nuevo (RJ01000050)",
            "Hola.",
            "",
            None,
        );
        let a = run(&c, url, &p, vec![], &calls).unwrap();
        assert_eq!(a.por_titulo.len(), 1);
        assert!(a.aviso_imagen.unwrap().contains("sin imagen"));
        let a = run(&c, url, &p, vec![], &calls).unwrap();
        assert!(matches!(
            insert(&c, &a, false, "Inglés", "RPG"),
            Err(AppError::InvalidInput(_))
        ));
        let g = insert(&c, &a, true, "Inglés", "RPG").unwrap();
        assert!(!g.summary.has_cover);
        // portada que no se puede convertir (p. ej. AVIF): se agrega sin imagen, con aviso
        let con_img = post(
            "juego-nuevo-rj01000050",
            "Juego Nuevo (RJ01000050)",
            "Hola.",
            "",
            Some("https://img.example/x.png"),
        );
        let b = run(
            &db(""),
            url,
            &con_img,
            b"\0\0\0\x1cftypavif".to_vec(),
            &calls,
        )
        .unwrap();
        assert!(b.cover.is_none() && b.aviso_imagen.unwrap().contains("sin imagen"));
        // la API devuelve otra publicación / código inválido
        let otra = post("otro", "Otro (RJ01000050)", "Hola.", "", None);
        assert!(run(&c, url, &otra, vec![], &calls).is_err());
        let mut mal = a.clone();
        mal.codigo = "RJ01000050".into();
        assert!(insert(&c, &mal, true, "Inglés", "RPG").is_err());
    }

    fn con_tags(mut p: Value, terms: Value) -> Value {
        p["tags"] = json!([1]);
        p["_embedded"]["wp:term"] = terms;
        p
    }

    fn term(tax: &str, name: &str) -> Value {
        json!({"taxonomy": tax, "name": name})
    }

    #[test]
    fn tags_reglas() {
        let base = post("x-rj01000001", "X", "d", "", None);
        let largo = "a".repeat(101);
        let p = con_tags(
            base.clone(),
            json!([
                [term("category", "Cat")],
                [
                    term("post_tag", "Action"),
                    term("post_tag", "  RPG \n Maker "),
                    term("post_tag", "action"),
                    term("post_tag", "Caf&eacute;"),
                    term("post_tag", "Cafe\u{301}"),
                    term("post_tag", "A&#8217;s"),
                    term("post_tag", &largo),
                    term("post_tag", "mal&#0;"),
                    term("post_tag", " ")
                ]
            ]),
        );
        assert_eq!(
            extraer_tags(&p).unwrap(),
            ["Action", "RPG Maker", "Café", "A’s"]
        );
        // sin tags: lista vacía; con ids pero sin términos incrustados: error
        assert!(extraer_tags(&base).unwrap().is_empty());
        let mut ids = base.clone();
        ids["tags"] = json!([1, 2]);
        assert!(extraer_tags(&ids).is_err());
        ids["_embedded"]["wp:term"] = json!([[term("category", "Cat")]]);
        assert!(extraer_tags(&ids).is_err());
        // tope de 50
        let muchos: Vec<Value> = (0..60)
            .map(|i| term("post_tag", &format!("t{i}")))
            .collect();
        let r = extraer_tags(&con_tags(base, json!([muchos]))).unwrap();
        assert_eq!((r.len(), r[49].as_str()), (50, "t49"));
    }

    fn contar(c: &Connection) -> (i64, i64, i64) {
        let n = |t: &str| {
            c.query_row(&format!("SELECT count(*) FROM {t}"), [], |r| r.get(0))
                .unwrap()
        };
        (n("juegos"), n("tags"), n("juego_tags"))
    }

    fn analizar_con(c: &Connection, p: &Value) -> Analysis {
        let url = format!("https://www.ryuugames.com/{}/", p["slug"].as_str().unwrap());
        run(c, &url, p, vec![], &Default::default()).unwrap()
    }

    #[test]
    fn tags_equivalentes_del_legacy_se_reutilizan() {
        // el legacy no normaliza: un tag con doble espacio o NFD no debe duplicarse
        let c = db("INSERT INTO tags(nombre) VALUES ('Big  breast'), ('Cafe\u{301}')");
        let p = con_tags(
            post("x-rj01000001", "X", "Hola.", "", None),
            json!([[
                term("post_tag", "Big Breast"),
                term("post_tag", "Café"),
                term("post_tag", "Nuevo")
            ]]),
        );
        let a = analizar_con(&c, &p);
        let (ex, nu) = clasificar_tags(&c, &a.tags).unwrap();
        assert_eq!(
            (ex, nu),
            (
                vec!["Big  breast".to_string(), "Cafe\u{301}".into()],
                vec!["Nuevo".to_string()]
            )
        );
        let antes = contar(&c);
        insert(&c, &a, false, "Inglés", "RPG").unwrap();
        assert_eq!(contar(&c), (antes.0 + 1, antes.1 + 1, antes.2 + 3));
    }

    #[test]
    fn analizar_tags_y_clasificar() {
        let c = db("INSERT INTO tags(nombre) VALUES ('action')");
        let p = con_tags(
            post("x-rj01000001", "X", "Hola.", "", None),
            json!([
                [term("category", "Cat")],
                [term("post_tag", "Action"), term("post_tag", "Nuevo")]
            ]),
        );
        let mut a = analizar_con(&c, &p);
        assert_eq!(a.tags, ["Action", "Nuevo"]);
        (a.tags_existentes, a.tags_nuevos) = clasificar_tags(&c, &a.tags).unwrap();
        let v = a.preview(1);
        assert_eq!(
            (
                v.tags_encontrados,
                v.tags_existentes,
                v.tags_nuevos,
                v.aviso_tags
            ),
            (
                vec!["Action".to_string(), "Nuevo".into()],
                vec!["action".to_string()],
                vec!["Nuevo".to_string()],
                None
            )
        );
        // sin tags
        let a = analizar_con(&c, &post("x-rj01000001", "X", "Hola.", "", None));
        assert!(a.tags.is_empty() && a.aviso_tags.is_none());
        // términos rotos: la importación sigue y avisa
        let mut rota = post("x-rj01000001", "X", "Hola.", "", None);
        rota["tags"] = json!([5]);
        let a = analizar_con(&c, &rota);
        assert!(
            a.tags.is_empty()
                && a.aviso_tags
                    .unwrap()
                    .starts_with("No se pudieron leer los tags")
        );
        // la solicitud pide los términos incrustados
        let calls = Default::default();
        run(
            &c,
            "https://www.ryuugames.com/x-rj01000001/",
            &p,
            vec![],
            &calls,
        )
        .unwrap();
        let u = calls.borrow()[0].clone();
        assert!(
            u.contains("wp%3Afeaturedmedia%2Cwp%3Aterm") && u.contains("%2Ctags%2C"),
            "{u}"
        );
    }

    #[test]
    fn insertar_tags_e_idioma() {
        let c = db("INSERT INTO tags(nombre) VALUES ('action')");
        let p = con_tags(
            post("x-rj01000001", "X", "Hola.", "", None),
            json!([[term("post_tag", "Action"), term("post_tag", "Nuevo")]]),
        );
        let a = analizar_con(&c, &p);
        let g = insert(&c, &a, false, "Japonés", "RPG").unwrap();
        assert_eq!(g.summary.idioma, "Japonés");
        assert_eq!(g.tags, ["action", "Nuevo"]);
        // 'Action' reutiliza 'action': solo se crea 'Nuevo'
        assert_eq!(contar(&c), (1, 2, 2));
        // idioma inválido: nada se escribe
        let b = analizar_con(&c, &post("y-rj01000002", "Y", "Hola.", "", None));
        assert!(insert(&c, &b, false, "  ", "RPG").is_err());
        assert_eq!(contar(&c), (1, 2, 2));
        // sin tags e idioma por defecto del diálogo
        let g = insert(&c, &b, false, "Inglés", "RPG").unwrap();
        assert_eq!((g.summary.idioma.as_str(), g.tags.len()), ("Inglés", 0));
        assert_eq!(contar(&c), (2, 2, 2));
        // duplicado por código: cero escrituras
        let antes = contar(&c);
        assert!(matches!(
            insert(&c, &a, true, "Inglés", "RPG"),
            Err(AppError::DuplicateCode(_))
        ));
        assert_eq!(contar(&c), antes);
    }

    #[test]
    fn insertar_tags_revierte_todo() {
        let c = db(
            "CREATE TRIGGER falla BEFORE INSERT ON juego_tags BEGIN SELECT RAISE(ABORT, 'no'); END",
        );
        let p = con_tags(
            post("x-rj01000001", "X", "Hola.", "", None),
            json!([[term("post_tag", "Nuevo")]]),
        );
        let a = analizar_con(&c, &p);
        assert!(insert(&c, &a, false, "Inglés", "RPG").is_err());
        assert_eq!(contar(&c), (0, 0, 0));
    }

    #[test]
    fn inferir_idioma_y_tipo() {
        let t = |v: &[&str]| v.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        let f = |v: &[&str]| inferir(&t(v), true);
        assert_eq!(
            f(&["Adventure", " eng ", "RPGM"]),
            (Some("Inglés"), Some("RPG"))
        );
        for en in ["ENG", "English", "english translated", "Eng Patch", "EN"] {
            assert_eq!(f(&[en]).0, Some("Inglés"), "{en}");
        }
        // no son tags de inglés
        assert_eq!(
            f(&["sweet princessENG", "Englishman", "Japanese"]).0,
            Some("Japonés")
        );
        for rpg in [
            "RPGM",
            "rpg",
            "RPG Maker",
            "RPGMaker MZ",
            "RPG Maker VX Ace",
            "RPGM MV",
        ] {
            assert_eq!(f(&[rpg]).1, Some("RPG"), "{rpg}");
        }
        assert_eq!(f(&["SRPG", "RPGN", "Action RPG"]).1, None);
        for vn in ["VN", "Visual Novel", "visual  novels"] {
            assert_eq!(f(&[vn]).1, Some("Visual Novel"), "{vn}");
        }
        // las dos: gana VN
        assert_eq!(f(&["RPGM", "VN"]).1, Some("Visual Novel"));
        assert_eq!(f(&[]), (Some("Japonés"), None));
        // tags ilegibles: no se infiere el idioma (la ausencia de ENG no significa nada)
        assert_eq!(inferir(&[], false), (None, None));
    }

    /// Publicación real sin RJ ni Steam (ejemplo del requerimiento), con sus tags.
    fn sin_codigo(titulo: &str) -> Value {
        con_tags(
            post("eng-my-beloved-wife-is-pierced", titulo, "Hola.", "", None),
            json!([
                [term("category", "English Translated")],
                [
                    term("post_tag", "ADV"),
                    term("post_tag", "ENG"),
                    term("post_tag", "VN")
                ]
            ]),
        )
    }

    #[test]
    fn importar_sin_codigo() {
        let c = db("INSERT INTO tags(nombre) VALUES ('adv')");
        let p = sin_codigo("[ENG] My Beloved Wife Is Pierced by Another Man&#8217;s Cock Right Before My Eyes, Moaning in Ecstasy");
        let a = analizar_con(&c, &p);
        assert_eq!(
            (a.codigo.as_str(), a.id_juego.as_str(), a.fuente),
            ("", "", "")
        );
        let pv = a.preview(1);
        assert_eq!(
            (pv.idioma_inferido, pv.tipo_inferido),
            (Some("Inglés"), Some("Visual Novel"))
        );
        assert!(pv.por_codigo.is_empty() && pv.por_titulo.is_empty() && pv.parecidos.is_empty());
        let g = insert(&c, &a, false, "Inglés", "Visual Novel").unwrap();
        assert_eq!(g.summary.codigo, "");
        assert_eq!(
            (g.summary.idioma.as_str(), g.summary.tipo.as_str()),
            ("Inglés", "Visual Novel")
        );
        assert_eq!(g.tags, ["adv", "ENG", "VN"]); // reutiliza «adv»; las categorías no son tags
        assert_eq!(contar(&c), (1, 3, 3));
        // reimportar: el título idéntico (normalizado) es el mismo juego → sin cambios
        let b = analizar_con(&c, &sin_codigo("My beloved wife is pierced by another man’s cock, right before my eyes — moaning in ecstasy (V1.1)"));
        assert_eq!(b.por_titulo.len(), 1);
        assert!(b.preview(2).por_titulo[0].codigo.is_empty());
        assert!(insert(&c, &b, true, "Inglés", "RPG").is_err());
        assert_eq!(contar(&c), (1, 3, 3));
        // otro juego sin código no choca con el anterior por tener ambos el código vacío
        let d = analizar_con(&c, &sin_codigo("Completely Different Game"));
        assert!(d.por_codigo.is_empty() && d.por_titulo.is_empty());
    }

    #[test]
    fn sin_codigo_parecidos_piden_confirmar() {
        let c = db("INSERT INTO juegos(titulo,codigo) VALUES ('My Beloved Wife Is Pierced','RY-RJ01000001'), ('Wife','RY-1'), ('Beloved Moaning','RY-2')");
        let a = analizar_con(
            &c,
            &sin_codigo("[ENG] My Beloved Wife Is Pierced Right Before My Eyes"),
        );
        // contiene todas las palabras del primero; los títulos cortos no cuentan
        assert_eq!(a.parecidos.iter().map(|r| r.id).collect::<Vec<_>>(), [1]);
        assert!(insert(&c, &a, false, "Inglés", "RPG")
            .unwrap_err()
            .to_string()
            .contains("confirma"));
        assert_eq!(contar(&c).0, 3);
        insert(&c, &a, true, "Inglés", "RPG").unwrap();
        assert_eq!(contar(&c).0, 4);
        // con código no se calculan parecidos (se mantiene el comportamiento anterior)
        let p = post(
            "x-rj01999999",
            "My Beloved Wife Is Pierced Right Before",
            "Hola.",
            "",
            None,
        );
        assert!(analizar_con(&c, &p).parecidos.is_empty());
    }

    #[test]
    fn portada_avif_solo_avisa() {
        let c = db("");
        let calls = Default::default();
        let p = post(
            "x-rj01000001",
            "X Juego",
            "Hola.",
            "",
            Some("https://img.example/c.AVIF?v=2"),
        );
        let a = run(
            &c,
            "https://www.ryuugames.com/x-rj01000001/",
            &p,
            vec![],
            &calls,
        )
        .unwrap();
        assert!(a.cover.is_none() && a.aviso_imagen.as_deref() == Some(AVISO_AVIF));
        assert_eq!(calls.borrow().len(), 1); // solo la API: la portada AVIF no se descarga
    }

    #[test]
    fn insertar_con_tipo_valida() {
        let c = db("");
        let a = analizar_con(&c, &post("x-rj01000001", "X Juego", "Hola.", "", None));
        assert!(insert(&c, &a, false, "Inglés", " ").is_err());
        assert_eq!(
            insert(&c, &a, false, "Japonés", "RPG")
                .unwrap()
                .summary
                .tipo,
            "RPG"
        );
    }

    /// Con red real: `cargo test en_vivo -- --ignored --nocapture`.
    #[test]
    #[ignore]
    fn en_vivo_unicode_y_varios_rj() {
        let c = db("");
        let ver = |url: &str| {
            let a = analyze(url, http_get, |id: &str, t: &str| find_dups(&c, id, t)).unwrap();
            println!(
                "{} | {} | {} | {:?}",
                a.titulo, a.codigo, a.fuente, a.alternativos
            );
            a.codigo
        };
        assert_eq!(
            ver("👉 (https://www.ryuugames.com/idol☆gyaku-rape-tenshi-tachi-no-omocha-ni-natta-ore-rj171936/) 🔥"),
            "RY-RJ171936"
        );
        assert_eq!(
            ver("https://www.ryuugames.com/eng-3d-custom-okazu-maker-rj01517134/"),
            "RY-RJ01517134"
        );
    }

    #[test]
    #[ignore]
    fn en_vivo() {
        let c = db("");
        let a = analyze(
            "https://www.ryuugames.com/eng-kameko-cosplay-love-story-uncensored/",
            http_get,
            |id: &str, t: &str| find_dups(&c, id, t),
        )
        .unwrap();
        println!(
            "{} | {} | {} | cover {}",
            a.titulo,
            a.codigo,
            a.descripcion.len(),
            a.cover.map_or(0, |c| c.len())
        );
        assert_eq!(a.codigo, "RY-4135050");
    }

    #[test]
    #[ignore = "red real"]
    fn en_vivo_tags() {
        let c = db("INSERT INTO tags(nombre) VALUES ('adventure')");
        let a = analyze(
            "https://www.ryuugames.com/eng-semen-extraction-mansion-rj01500693/",
            http_get,
            |id: &str, t: &str| find_dups(&c, id, t),
        )
        .unwrap();
        let (ex, nu) = clasificar_tags(&c, &a.tags).unwrap();
        println!("{:?} | existentes {ex:?} | nuevos {nu:?}", a.tags);
        assert!(a.tags.len() >= 5 && !a.tags.iter().any(|t| t == "English Translated"));
        assert_eq!(ex, ["adventure"]);
        let g = insert(&c, &a, false, "Inglés", "RPG").unwrap();
        assert_eq!(g.summary.idioma, "Inglés");
        assert_eq!(contar(&c), (1, a.tags.len() as i64, a.tags.len() as i64));
    }

    #[test]
    #[ignore = "red real"]
    fn en_vivo_sin_codigo() {
        let c = db("");
        let a = analyze(
            "https://www.ryuugames.com/eng-my-beloved-wife-is-pierced-by-another-mans-cock-right-before-my-eyes-moaning-in-ecstasy/",
            http_get,
            |id: &str, t: &str| find_dups(&c, id, t),
        )
        .unwrap();
        let pv = a.preview(1);
        println!(
            "{} | {:?} | {:?} {:?}",
            a.titulo, a.tags, pv.idioma_inferido, pv.tipo_inferido
        );
        // antes sin código: la publicación enlaza su ficha de VNDB (comprobado el 2026-12-30)
        assert_eq!((a.codigo.as_str(), a.fuente), ("RY-v10210", "VNDB"));
        assert_eq!(pv.idioma_inferido, Some("Inglés"));
        assert_eq!(pv.tipo_inferido, Some("Visual Novel"));
        assert_eq!(a.aviso_imagen.as_deref(), Some(AVISO_AVIF));
        let g = insert(&c, &a, false, "Inglés", "Visual Novel").unwrap();
        assert_eq!(g.tags.len(), a.tags.len());
    }
}
