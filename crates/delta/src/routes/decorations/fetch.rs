use company_database::{Database, DecorationStatus, User};
use company_result::{create_error, Result};
use rocket::serde::json::Json;
use rocket::State;

use super::{decoration_response_with_lottie, DecorationResponse};

/// # Fetch Decoration
///
/// Fetch a decoration by its ID. Includes full Lottie JSON data.
/// Approved decorations are public; pending and rejected ones are visible
/// only to their creator and to privileged users.
#[openapi(tag = "Decorations")]
#[get("/<id>")]
pub async fn fetch_decoration(
    db: &State<Database>,
    user: Option<User>,
    id: String,
) -> Result<Json<DecorationResponse>> {
    let decoration = db.fetch_decoration(&id).await?;

    if !matches!(decoration.status, DecorationStatus::Approved) {
        let allowed = user
            .as_ref()
            .is_some_and(|u| u.privileged || u.id == decoration.creator_id);
        if !allowed {
            return Err(create_error!(NotFound));
        }
    }

    Ok(Json(decoration_response_with_lottie(decoration)))
}
