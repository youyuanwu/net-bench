//! HTTP/3 endpoints for the shared unary gRPC benchmark.

use std::num::NonZeroUsize;
use std::path::PathBuf;
use tokio::runtime::{Builder, Runtime};

#[derive(clap::Args)]
pub struct Options {
    #[arg(long, value_parser = ["h3"])]
    pub mode: String,
    #[arg(long, value_parser = ["quinn"])]
    pub transport: String,
    #[arg(long)]
    pub cert: PathBuf,
    #[arg(long)]
    pub threads: NonZeroUsize,
    #[arg(long)]
    pub connections: NonZeroUsize,
    #[arg(long)]
    pub in_flight: NonZeroUsize,
    #[arg(long)]
    pub payload: usize,
}

impl Options {
    pub fn runtime(&self) -> std::io::Result<Runtime> {
        tracing_subscriber::fmt()
            .with_ansi(false)
            .with_writer(std::io::stderr)
            .with_env_filter(tracing_subscriber::EnvFilter::from_default_env())
            .init();
        Builder::new_multi_thread()
            .worker_threads(self.threads.get())
            .enable_all()
            .build()
    }
}
