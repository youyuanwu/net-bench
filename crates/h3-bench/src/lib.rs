//! HTTP/3 endpoints for the shared unary gRPC benchmark.

use std::num::NonZeroUsize;
use std::path::PathBuf;
use tokio::runtime::{Builder, Runtime};

mod cpu;

#[derive(Clone, Copy, clap::ValueEnum)]
pub enum Transport {
    Quinn,
    S2n,
    Msquic,
    Quiche,
}

impl Transport {
    pub fn flavor(self) -> &'static str {
        match self {
            Self::Quinn => "h3-quinn",
            Self::S2n => "h3-s2n",
            Self::Msquic => "h3-msquic",
            Self::Quiche => "h3-quiche",
        }
    }
}

#[derive(clap::Args)]
pub struct Options {
    #[arg(long, value_parser = ["h3"])]
    pub mode: String,
    #[arg(long, value_enum)]
    pub transport: Transport,
    #[arg(long)]
    pub cert: PathBuf,
    #[arg(long)]
    pub threads: NonZeroUsize,
    #[arg(long, value_delimiter = ',', requires = "quic_cpus")]
    app_cpus: Vec<usize>,
    #[arg(long, value_delimiter = ',', requires = "app_cpus")]
    quic_cpus: Vec<usize>,
    #[arg(long)]
    pub connections: NonZeroUsize,
    #[arg(long)]
    pub in_flight: NonZeroUsize,
    #[arg(long)]
    pub payload: usize,
}

impl Options {
    // Streams can still be awaiting ACKs after their RPC completes. Allow
    // a second window for retiring streams and retain the small-load default.
    pub fn stream_credit(&self) -> u64 {
        self.in_flight.get().saturating_mul(2).max(100) as u64
    }

    pub fn msquic_settings(
        &self,
    ) -> Result<tonic_h3::msquic::msquic_h3::msquic::Settings, tonic_h3::Error> {
        use tonic_h3::msquic::msquic_h3::msquic::Settings;
        Ok(Settings::new()
            .set_PeerBidiStreamCount(self.stream_credit().try_into()?)
            .set_PeerUnidiStreamCount(100))
    }

    pub fn runtime(&self) -> Result<Runtime, tonic_h3::Error> {
        let workers = if matches!(self.transport, Transport::Msquic) {
            cpu::configure(&self.app_cpus, &self.quic_cpus, self.threads.get())?;
            self.app_cpus.len()
        } else {
            if !self.app_cpus.is_empty() || !self.quic_cpus.is_empty() {
                return Err("separate application and QUIC CPU sets require MsQuic".into());
            }
            self.threads.get()
        };
        tracing_subscriber::fmt()
            .with_ansi(false)
            .with_writer(std::io::stderr)
            .with_env_filter(tracing_subscriber::EnvFilter::from_default_env())
            .init();
        if workers == 1 {
            Ok(Builder::new_current_thread().enable_all().build()?)
        } else {
            Ok(Builder::new_multi_thread()
                .worker_threads(workers)
                .enable_all()
                .build()?)
        }
    }
}
