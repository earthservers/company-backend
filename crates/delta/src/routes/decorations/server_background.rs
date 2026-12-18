use company_database::{
    util::{permissions::DatabasePermissionQuery, reference::Reference},
    Database, DecorationCategory, DecorationEquip, DecorationStatus, PartialServer, Server, User,
};
use company_permissions::{calculate_server_permissions, ChannelPermission};
use company_result::{create_error, Result};
use rocket::{serde::json::Json, State};
use rocket_empty::EmptyResponse;
use schemars::JsonSchema;
use serde::Deserialize;

#[derive(Debug, Deserialize, JsonSchema)]
pub struct DataServerBackground {
    /// Id of an approved chat background decoration
    pub decoration_id: String,
}

/// Fetch the server and check the user may change how it looks
async fn server_for_editing(db: &Database, user: &User, target: Reference<'_>) -> Result<Server> {
    let server = target.as_server(db).await?;
    let mut query = DatabasePermissionQuery::new(db, user).server(&server);
    calculate_server_permissions(&mut query)
        .await
        .throw_if_lacking_channel_permission(ChannelPermission::ManageServer)?;
    Ok(server)
}

/// # Set Server Chat Background
///
/// Show a chat background decoration behind the messages of every channel
/// in a server. Requires Manage Server; a paid decoration must be owned by
/// whoever sets it. Members see it through the usual ServerUpdate event.
#[openapi(tag = "Decorations")]
#[put("/servers/<target>/background", data = "<data>")]
pub async fn set_server_background(
    db: &State<Database>,
    user: User,
    target: Reference<'_>,
    data: Json<DataServerBackground>,
) -> Result<EmptyResponse> {
    let mut server = server_for_editing(db, &user, target).await?;
    let decoration = db.fetch_decoration(&data.decoration_id).await?;

    if !matches!(decoration.status, DecorationStatus::Approved) {
        return Err(create_error!(InvalidOperation));
    }
    if decoration.category != DecorationCategory::ChatBackground {
        return Err(create_error!(FailedValidation {
            error: "Only chat backgrounds can be used as a server background".to_string()
        }));
    }
    if !decoration.is_free
        && decoration.price_coins > 0
        && !db.user_owns_decoration(&user.id, &decoration.id).await?
    {
        return Err(create_error!(FailedValidation {
            error: "You must own this decoration to use it on a server".to_string()
        }));
    }

    let mut decorations = server.active_decorations.clone().unwrap_or_default();
    decorations.retain(|d| d.slot != DecorationCategory::ChatBackground);
    decorations.push(DecorationEquip {
        decoration_id: decoration.id,
        slot: DecorationCategory::ChatBackground,
    });

    server
        .update(
            db,
            PartialServer {
                active_decorations: Some(decorations),
                ..Default::default()
            },
            vec![],
        )
        .await?;
    Ok(EmptyResponse)
}

/// # Remove Server Chat Background
///
/// Stop showing a chat background in a server. Requires Manage Server.
#[openapi(tag = "Decorations")]
#[delete("/servers/<target>/background")]
pub async fn remove_server_background(
    db: &State<Database>,
    user: User,
    target: Reference<'_>,
) -> Result<EmptyResponse> {
    let mut server = server_for_editing(db, &user, target).await?;

    let mut decorations = server.active_decorations.clone().unwrap_or_default();
    let before = decorations.len();
    decorations.retain(|d| d.slot != DecorationCategory::ChatBackground);
    if decorations.len() == before {
        return Ok(EmptyResponse);
    }

    server
        .update(
            db,
            PartialServer {
                active_decorations: Some(decorations),
                ..Default::default()
            },
            vec![],
        )
        .await?;
    Ok(EmptyResponse)
}
