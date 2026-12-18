use company_database::Database;
use revolt_rocket_okapi::revolt_okapi::openapi3::{self, MediaType, RefOr};
use rocket::http::{ContentType, Header};
use rocket::response::{self, Responder, Response};
use rocket::State;
use schemars::schema::{InstanceType, SchemaObject, SingleOrVec};
use std::io::Cursor;

/// Response type that serves binary asset data with appropriate headers.
pub struct AssetResponse {
    pub data: Vec<u8>,
    pub content_type: String,
    pub filename: String,
}

/// Types a browser displays without running anything. Everything else (HTML,
/// SVG, PDF, XML, ...) is sent as a download, so an uploaded file can never run
/// script on the API's origin when someone opens its URL.
fn renders_inline_safely(content_type: &ContentType) -> bool {
    let top = content_type.top().as_str().to_ascii_lowercase();
    let sub = content_type.sub().as_str().to_ascii_lowercase();
    match top.as_str() {
        "image" => matches!(sub.as_str(), "png" | "jpeg" | "gif" | "webp" | "avif"),
        "video" | "audio" => true,
        "text" => sub == "plain",
        _ => false,
    }
}

/// `attachment` plus a filename reduced to characters that cannot break out of
/// the quoted header value.
fn attachment_disposition(filename: &str) -> String {
    let safe: String = filename
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '-' | '_'))
        .take(100)
        .collect();
    if safe.is_empty() {
        "attachment".to_owned()
    } else {
        format!("attachment; filename=\"{safe}\"")
    }
}

impl<'r> Responder<'r, 'static> for AssetResponse {
    fn respond_to(self, _: &'r rocket::Request<'_>) -> response::Result<'static> {
        let content_type =
            ContentType::parse_flexible(&self.content_type).unwrap_or(ContentType::Binary);

        let mut response = Response::build();
        if !renders_inline_safely(&content_type) {
            response.header(Header::new(
                "Content-Disposition",
                attachment_disposition(&self.filename),
            ));
        }

        response
            .header(content_type)
            // Applies only when the asset is opened as a page: no scripts, no
            // same-origin access. <img>, <video> and fetch() ignore it.
            .header(Header::new(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; sandbox",
            ))
            .header(Header::new(
                "Cache-Control",
                "public, max-age=604800, immutable",
            ))
            // The CORS headers only come with an Origin header (the cors fairing), and the
            // response is cached for a week: without Vary the browser reused a copy it fetched
            // for a plain <img> (no Origin, no CORS headers) to answer a later fetch() from the
            // app, which then failed as a CORS error. Keyed by Origin, the two don't collide.
            .header(Header::new("Vary", "Origin"))
            .header(Header::new("X-Content-Type-Options", "nosniff"))
            .sized_body(self.data.len(), Cursor::new(self.data))
            .ok()
    }
}

impl revolt_rocket_okapi::response::OpenApiResponderInner for AssetResponse {
    fn responses(
        _gen: &mut revolt_rocket_okapi::gen::OpenApiGenerator,
    ) -> std::result::Result<openapi3::Responses, revolt_rocket_okapi::OpenApiError> {
        let mut responses = schemars::Map::new();
        let mut content = schemars::Map::new();

        content.insert(
            "application/octet-stream".to_owned(),
            MediaType {
                schema: Some(SchemaObject {
                    instance_type: Some(SingleOrVec::Single(Box::new(InstanceType::String))),
                    format: Some("binary".to_owned()),
                    ..Default::default()
                }),
                ..Default::default()
            },
        );

        responses.insert(
            "200".to_string(),
            RefOr::Object(openapi3::Response {
                description: "Binary asset data".to_string(),
                content,
                ..Default::default()
            }),
        );

        Ok(openapi3::Responses {
            responses,
            ..Default::default()
        })
    }
}

/// # Serve Asset
///
/// Serves a binary asset (avatar, icon, emoji, banner) from MongoDB.
/// Assets are cached for 7 days with immutable cache semantics.
#[openapi(tag = "Assets")]
#[get("/<id>")]
pub async fn serve_asset(
    db: &State<Database>,
    id: String,
) -> std::result::Result<AssetResponse, rocket::http::Status> {
    let asset = db
        .fetch_asset(&id)
        .await
        .map_err(|_| rocket::http::Status::NotFound)?;

    Ok(AssetResponse {
        data: asset.data,
        content_type: asset.content_type,
        filename: asset.filename,
    })
}
