use std::time::{self, Duration};

use crate::{hardware::servo, web::api};

use super::ASSETS;
use axum::{
    Json, Router,
    http::StatusCode,
    routing::{get, post},
};
use serde::{Deserialize, Serialize};

#[tokio::main(flavor = "current_thread")]
pub async fn run() {
    tracing_subscriber::fmt::init();

    let app = Router::new()
        .route("/", get(index))
        .route("/control/dispense", post(dispense));

    let listener = tokio::net::TcpListener::bind("127.0.0.1:80").await.unwrap();
    axum::serve(listener, app).await.unwrap();
}

// basic handler that responds with a static string
async fn root() -> &'static str {
    "Hello, World!"
}

// serve index.html at "/"
async fn index() -> Result<axum::response::Html<String>, (StatusCode, String)> {
    match ASSETS.get_file("index.html") {
        Some(file) => match std::str::from_utf8(file.contents()) {
            Ok(s) => Ok(axum::response::Html(s.to_string())),
            Err(e) => Err((
                StatusCode::INTERNAL_SERVER_ERROR,
                format!("Invalid UTF-8 in index.html: {}", e),
            )),
        },
        None => Err((StatusCode::NOT_FOUND, "index.html not found".to_string())),
    }
}

// turn servo at /control/dispense
async fn dispense() -> (StatusCode, String) {
    // Run the blocking servo operation in the background so we can respond
    // immediately
    std::thread::spawn(|| {
        print!("Dispensing...");
        servo::rotate(1.0, time::Duration::from_secs(2));
        print!(" ✔\n");
    });

    (StatusCode::OK, "Dispensing started".to_string())
}
