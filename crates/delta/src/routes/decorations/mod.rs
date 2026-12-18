use company_database::Decoration;
use revolt_rocket_okapi::revolt_okapi::openapi3::OpenApi;
use rocket::Route;
use schemars::JsonSchema;
use serde::Serialize;

mod equip;
mod fetch;
mod list;
mod moderate;
mod mine;
mod owned;
mod pending;
mod purchase;
mod server_background;
pub mod submit;
mod studio_submit;
mod update;

pub fn routes() -> (Vec<Route>, OpenApi) {
    openapi_get_routes_spec![
        submit::submit_decoration,
        studio_submit::studio_submit_decoration,
        update::update_decoration,
        pending::list_pending_decorations,
        mine::list_my_decorations,
        list::list_decorations,
        owned::list_owned_decorations,
        fetch::fetch_decoration,
        equip::equip_decoration,
        equip::unequip_decoration,
        moderate::moderate_decoration,
        purchase::purchase_decoration,
        server_background::set_server_background,
        server_background::remove_server_background,
    ]
}

/// API response type for a Decoration (derives JsonSchema for OpenAPI)
#[derive(Debug, Serialize, JsonSchema)]
pub struct DecorationResponse {
    /// Unique Id
    #[serde(rename = "_id")]
    pub id: String,
    /// User who submitted this decoration
    pub creator_id: String,
    /// Display name
    pub name: String,
    /// Description
    pub description: String,
    /// Autumn file ID (legacy static assets)
    #[serde(skip_serializing_if = "Option::is_none")]
    pub asset_id: Option<String>,
    /// Asset file type (legacy)
    #[serde(skip_serializing_if = "Option::is_none")]
    pub asset_type: Option<String>,
    /// Whether this decoration has Lottie animation data
    pub has_lottie: bool,
    /// Lottie JSON animation data (only included when fetching individual decoration)
    #[serde(skip_serializing_if = "Option::is_none")]
    pub lottie_json: Option<serde_json::Value>,
    /// Category
    pub category: String,
    /// Moderation status
    pub status: String,
    /// Canvas width in pixels
    pub canvas_width: u32,
    /// Canvas height in pixels
    pub canvas_height: u32,
    /// Animation duration in seconds
    pub duration_seconds: f64,
    /// Frames per second
    pub fps: u32,
    /// Whether this decoration is free
    pub is_free: bool,
    /// Price in EarthCoins (1 coin = $0.01 USD). 0 = free.
    pub price_coins: u32,
    /// Thumbnail URL for marketplace
    #[serde(skip_serializing_if = "Option::is_none")]
    pub thumbnail_url: Option<String>,
    /// Download count
    pub download_count: u64,
    /// Active users count
    pub active_users_count: u64,
    /// Creation timestamp (ISO 8601)
    pub created_at: String,
    /// Approval timestamp (ISO 8601)
    #[serde(skip_serializing_if = "Option::is_none")]
    pub approved_at: Option<String>,
    /// Rejection reason
    #[serde(skip_serializing_if = "Option::is_none")]
    pub rejected_reason: Option<String>,
}

impl From<Decoration> for DecorationResponse {
    fn from(d: Decoration) -> Self {
        DecorationResponse {
            id: d.id,
            creator_id: d.creator_id,
            name: d.name,
            description: d.description,
            asset_id: d.asset_id,
            asset_type: d.asset_type,
            has_lottie: d.lottie_json.is_some(),
            lottie_json: None, // Not included in list responses by default
            category: format!("{:?}", d.category),
            status: format!("{:?}", d.status),
            canvas_width: d.canvas_width,
            canvas_height: d.canvas_height,
            duration_seconds: d.duration_seconds,
            fps: d.fps,
            is_free: d.is_free,
            price_coins: d.price_coins,
            // Rows stored before the check existed are filtered on the way out
            thumbnail_url: safe_thumbnail(d.thumbnail_url),
            download_count: d.download_count,
            active_users_count: d.active_users_count,
            created_at: d.created_at.to_string(),
            approved_at: d.approved_at.map(|t| t.to_string()),
            rejected_reason: d.rejected_reason,
        }
    }
}

/// Largest inline thumbnail kept (a whole `data:` URL), in bytes
const MAX_THUMBNAIL_DATA_URL: usize = 1024 * 1024;

/// Keep a decoration thumbnail only if loading it tells nobody who looked:
/// an inline image (`data:image/...;base64,`, as Studio sends) or an https
/// file on earthservers.net. Anything else is dropped (clients then draw
/// the Lottie). A creator's own server in this field would collect the IP
/// address of everyone who browses the marketplace or sees a profile
/// wearing the decoration.
pub fn safe_thumbnail(thumbnail: Option<String>) -> Option<String> {
    let thumbnail = thumbnail?;
    let value = thumbnail.trim();

    if let Some(rest) = value.strip_prefix("data:image/") {
        // No SVG: it can reference outside resources
        let (mime, data) = rest.split_once(";base64,")?;
        let known = matches!(mime, "png" | "jpeg" | "jpg" | "webp" | "gif");
        let base64 = !data.is_empty()
            && data
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'+' | b'/' | b'='));
        return (known && base64 && value.len() <= MAX_THUMBNAIL_DATA_URL)
            .then(|| value.to_string());
    }

    // Parsed the way browsers parse it, so "\\", "@" and port tricks
    // can't make a foreign host look like ours.
    let url = url::Url::parse(value).ok()?;
    let host = url.host_str()?.to_ascii_lowercase();
    let ours = host == "earthservers.net" || host.ends_with(".earthservers.net");
    let serialized = url.to_string();
    // Clients also put it in CSS url('...'): nothing that closes the string
    let css_safe = !serialized
        .chars()
        .any(|c| matches!(c, '\'' | '"' | '(' | ')' | '\\') || c.is_whitespace());
    (url.scheme() == "https"
        && ours
        && css_safe
        && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none())
    .then_some(serialized)
}

#[cfg(test)]
mod thumbnail_tests {
    use super::safe_thumbnail;

    fn keep(v: &str) -> bool {
        safe_thumbnail(Some(v.to_string())).is_some()
    }

    #[test]
    fn keeps_inline_images_and_our_files() {
        assert!(keep("data:image/png;base64,iVBORw0KGgo="));
        assert!(keep("data:image/webp;base64,UklGRg=="));
        assert!(keep("https://files.earthservers.net/attachments/abc"));
        assert!(keep("https://earthservers.net/x.png"));
    }

    #[test]
    fn drops_anything_that_could_reach_another_server() {
        assert!(!keep("https://tracker.example/pixel.png"));
        assert!(!keep("http://files.earthservers.net/a"));
        assert!(!keep("https://earthservers.net.evil.com/a"));
        assert!(!keep("https://evilearthservers.net/a"));
        assert!(!keep("https://earthservers.net@evil.com/a"));
        assert!(!keep("https://evil.com\\.earthservers.net/a"));
        assert!(!keep("https://files.earthservers.net:8443/a"));
        assert!(!keep("https://files.earthservers.net/a');background:url('https://evil.com"));
        assert!(!keep("//evil.com/a"));
        assert!(!keep("data:image/svg+xml;base64,PHN2Zz4="));
        assert!(!keep("data:text/html;base64,PGgxPg=="));
        assert!(!keep("data:image/png;base64,<script>"));
        assert!(!keep(&format!("data:image/png;base64,{}", "A".repeat(1024 * 1024))));
        assert!(safe_thumbnail(None).is_none());
    }
}

/// Convert with lottie_json included (for individual fetch)
///
/// Animations stored before `validate_lottie_safety` existed are checked
/// again here and withheld if they fail, so old rows cannot reach clients.
pub fn decoration_response_with_lottie(d: Decoration) -> DecorationResponse {
    let lottie: Option<serde_json::Value> = d
        .lottie_json
        .as_ref()
        .and_then(|s| serde_json::from_str(s).ok())
        .filter(|v| match validate_lottie_safety(v) {
            Ok(()) => true,
            Err(reason) => {
                log::warn!("withholding lottie_json of decoration {}: {reason}", d.id);
                false
            }
        });
    let mut resp = DecorationResponse::from(d);
    resp.lottie_json = lottie;
    resp
}

/// Reject Lottie data that would run code or load third-party content in the
/// client of everyone who sees the decoration.
///
/// * Expressions: a string under an `x` key is a JavaScript expression, which
///   the full lottie-web build runs through `eval`. Lottie's other `x` fields
///   (easing handles, split positions) are numbers, arrays or objects.
/// * Image assets must be embedded `data:` URIs: a plain `assets[].p` path
///   makes every viewer fetch a URL the uploader chose.
/// * Fonts: lottie-web turns `fonts.list[].fPath` into a stylesheet link and
///   pastes `fFamily` into CSS, so paths are refused and names restricted.
pub fn validate_lottie_safety(lottie: &serde_json::Value) -> Result<(), &'static str> {
    use serde_json::Value;

    // serde_json caps nesting at 128 levels when parsing, which bounds this.
    fn has_expression(v: &Value) -> bool {
        match v {
            Value::Object(map) => map
                .iter()
                .any(|(k, v)| (k == "x" && v.is_string()) || has_expression(v)),
            Value::Array(items) => items.iter().any(has_expression),
            _ => false,
        }
    }
    if has_expression(lottie) {
        return Err("Lottie expressions are not allowed");
    }

    for asset in lottie.get("assets").and_then(Value::as_array).into_iter().flatten() {
        if let Some(path) = asset.get("p").and_then(Value::as_str) {
            if !path.starts_with("data:") {
                return Err("Image assets must be embedded as data: URIs");
            }
        }
    }

    for font in lottie.pointer("/fonts/list").and_then(Value::as_array).into_iter().flatten() {
        if font.get("fPath").is_some_and(|p| p.as_str() != Some("")) {
            return Err("Fonts may not be loaded from a path");
        }
        for key in ["fFamily", "fName", "fStyle"] {
            let Some(value) = font.get(key) else { continue };
            let safe = value.as_str().is_some_and(|s| {
                s.chars()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, ' ' | '-' | '_'))
            });
            if !safe {
                return Err("Font names may only contain letters, digits, spaces, '-' and '_'");
            }
        }
    }

    Ok(())
}

#[cfg(test)]
mod lottie_safety_tests {
    use super::validate_lottie_safety;
    use serde_json::json;

    #[test]
    fn accepts_plain_animation() {
        let lottie = json!({
            "v": "5.7.4", "fr": 30, "ip": 0, "op": 60, "w": 512, "h": 512,
            "assets": [{ "id": "img_0", "w": 10, "h": 10, "e": 1, "p": "data:image/png;base64,AAAA" }],
            "fonts": { "list": [{ "fName": "Inter-Bold", "fFamily": "Inter", "fStyle": "Bold" }] },
            "layers": [{ "ks": {
                "p": { "s": true, "x": { "a": 0, "k": 10 }, "y": { "a": 0, "k": 20 } },
                "o": { "a": 1, "k": [{ "t": 0, "s": [0], "i": { "x": [0.8], "y": [1] }, "o": { "x": 0.2, "y": 0 } }] }
            } }]
        });
        assert_eq!(validate_lottie_safety(&lottie), Ok(()));
    }

    #[test]
    fn rejects_expression_anywhere() {
        let lottie = json!({ "layers": [{ "ks": { "r": { "a": 0, "k": 0, "x": "fetch('//evil')" } } }] });
        assert!(validate_lottie_safety(&lottie).is_err());
    }

    #[test]
    fn rejects_remote_image_asset() {
        let lottie = json!({ "assets": [{ "id": "img_0", "u": "https://evil.example/", "p": "a.png" }] });
        assert!(validate_lottie_safety(&lottie).is_err());
    }

    #[test]
    fn rejects_font_path_and_css_in_names() {
        let with_path = json!({ "fonts": { "list": [{ "fFamily": "X", "fPath": "https://evil.example/x.css", "origin": 1 }] } });
        assert!(validate_lottie_safety(&with_path).is_err());
        let css_name = json!({ "fonts": { "list": [{ "fFamily": "X;} body{display:none" }] } });
        assert!(validate_lottie_safety(&css_name).is_err());
    }
}
