//! Server stdout is a JSON Lines control channel. Diagnostics belong on stderr.

use serde::Serialize;
use std::io::{self, Write};
use std::net::SocketAddr;

#[derive(Serialize)]
#[serde(tag = "event", rename_all = "lowercase")]
enum Event {
    Ready {
        backend: &'static str,
        address: SocketAddr,
    },
    Shutdown {
        status: &'static str,
    },
}

fn emit(event: Event) -> io::Result<()> {
    let mut out = io::stdout().lock();
    writeln!(out, "{}", serde_json::to_string(&event)?)?;
    out.flush()
}

pub fn ready(backend: &'static str, address: impl Into<SocketAddr>) -> io::Result<()> {
    emit(Event::Ready {
        backend,
        address: address.into(),
    })
}

pub fn shutdown() -> io::Result<()> {
    emit(Event::Shutdown { status: "ok" })
}
