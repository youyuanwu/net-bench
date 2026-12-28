//! Shared endpoint options and connection setup for TCP and native RDMA.

use crate::streams::{self, PollMode};
use bench_common::{Measurement, Report};
use rdma_io::v3::stream::{
    DEFAULT_RING_CAPACITY, DEFAULT_RING_MAX_MESSAGE_SIZE, ReadRingConfig, RrsocketConfig,
};
use std::net::SocketAddr;
use std::path::PathBuf;
use std::time::Duration;

pub type BenchResult = bench_common::BenchResult<PollMode>;

#[derive(clap::Args)]
pub struct EndpointArgs {
    #[arg(long, default_value = "rh2", value_parser = ["rh2", "tcp", "rh1", "tcp1", "echo", "stream-echo"])]
    pub mode: String,
    /// V3: shared-fd (default), fd or busy-poll. Rsocket: blocking (default) or busy-poll.
    #[arg(long, value_enum, default_value_if("transport", "rsocket", "blocking"))]
    pub completion_mode: Option<PollMode>,
    #[arg(long, default_value = "send-recv", value_parser = ["tcp", "send-recv", "read-ring", "credit-ring", "rrsocket", "rsocket"])]
    pub transport: String,
    #[arg(long, default_value_t = 2)]
    pub connections: usize,
    /// Pipeline depth per connection. Match both peers for SEND/RECV.
    #[arg(long, default_value_t = 1)]
    pub in_flight: usize,
    #[arg(long, default_value_t = 64)]
    pub payload: usize,
    #[arg(long, default_value_t = DEFAULT_RING_MAX_MESSAGE_SIZE)]
    ring_max_msg: usize,
    /// Read-ring pipeline (43) or credit-ring window (32).
    #[arg(long, default_value_t = 0)]
    ring_queue_depth: usize,
    /// Require the native ring capacity expected by the controller.
    #[arg(long)]
    ring_capacity: Option<usize>,
    /// Require the advertised read-ring notification window, excluding token and FIN.
    #[arg(long)]
    ring_recv_window: Option<usize>,
    /// Require the rrsocket SQ depth expected by the controller.
    #[arg(long)]
    rrsocket_send_depth: Option<u16>,
    /// Require the advertised rrsocket DATA window, excluding control slots.
    #[arg(long)]
    rrsocket_recv_window: Option<u16>,
    #[arg(long, default_value = "build/certs/cert.pem")]
    pub cert: PathBuf,
    #[arg(long, default_value = "build/certs/key.pem")]
    pub key: PathBuf,
}

impl EndpointArgs {
    pub fn runtime(
        &self,
        threads: usize,
    ) -> Result<tokio::runtime::Runtime, Box<dyn std::error::Error>> {
        if self.ring_recv_window.is_some_and(|window| {
            self.transport != "read-ring" || window != ReadRingConfig::default().recv_pipeline
        }) {
            return Err("unsupported native read-ring notification window".into());
        }
        if self.transport == "rrsocket" {
            let config = RrsocketConfig::default();
            if self
                .ring_capacity
                .is_some_and(|n| n != config.send_capacity || n != config.receive_capacity)
                || self
                    .rrsocket_send_depth
                    .is_some_and(|n| n != config.send_depth)
                || self
                    .rrsocket_recv_window
                    .is_some_and(|n| n != config.recv_window)
            {
                return Err(format!("rrsocket requires the native defaults: {config:?}").into());
            }
        } else if self.rrsocket_send_depth.is_some() || self.rrsocket_recv_window.is_some() {
            return Err("rrsocket queue settings require --transport rrsocket".into());
        } else if let Some(capacity) = self.ring_capacity
            && (!matches!(self.transport.as_str(), "read-ring" | "credit-ring")
                || capacity != DEFAULT_RING_CAPACITY)
        {
            return Err(format!(
                "--ring-capacity requires a {DEFAULT_RING_CAPACITY}-byte native ring"
            )
            .into());
        }
        streams::validate(
            &self.mode,
            &self.transport,
            self.ring_max_msg,
            self.ring_queue_depth,
            self.completion_mode,
        )?;
        tracing_subscriber::fmt()
            .with_ansi(false)
            .with_writer(std::io::stderr)
            .with_env_filter(tracing_subscriber::EnvFilter::from_default_env())
            .init();
        let mut builder = tokio::runtime::Builder::new_multi_thread();
        if threads > 0 {
            builder.worker_threads(threads);
        }
        Ok(builder.enable_all().build()?)
    }
}

#[derive(Clone, Debug)]
pub struct ClientOpts {
    pub completion_mode: PollMode,
    pub connect: SocketAddr,
    pub connections: usize,
    pub threads: usize,
    /// Concurrent in-flight RPCs per connection (h2). HTTP/1.1 has no
    /// multiplexing and treats this as 1.
    pub in_flight: usize,
    pub warmup: u64,
    pub duration: u64,
    /// Payload size in bytes; the runner builds the request body from this.
    pub payload: usize,
    pub target_rps: Option<u64>,
    pub echo_diagnostics: bool,
    pub cert: PathBuf,
    pub key: PathBuf,
    pub report: Report,
}

impl ClientOpts {
    pub fn result(
        &self,
        mode: &str,
        transport: &str,
        depth: usize,
        measurement: Measurement,
    ) -> BenchResult {
        let backend = match transport {
            "tcp" => "tcp",
            "rsocket" => "rsocket",
            _ => "rdma",
        };
        BenchResult::new(
            backend,
            mode,
            transport,
            self.connections,
            self.threads,
            depth,
            measurement,
        )
    }
}

/// Server-side run parameters shared by all gRPC/HTTP benchmark modes.
#[derive(Clone, Debug)]
pub struct ServerOpts {
    pub bind: SocketAddr,
    pub connections: usize,
    pub payload: usize,
    pub completion_mode: PollMode,
    pub cert: PathBuf,
    pub key: PathBuf,
}

/// Establish one connection with bounded retries and backoff.
///
/// read-ring's RDMA-CM is flaky under connect churn on the Azure MANA RoCEv2
/// preview: a connection can transiently fail the handshake ("expected
/// Established, got Unreachable") or hang mid-handshake. A single-attempt connect
/// would abort the entire benchmark whenever any one of the N connections trips,
/// masking data-path results as setup flakiness. Retry each connection up to
/// `MAX_ATTEMPTS` times with linear backoff; bound every attempt with
/// `per_attempt` so a hung handshake is retried rather than blocking forever.
pub async fn connect_with_retry<T, F, Fut>(
    what: &str,
    per_attempt: Duration,
    make: F,
) -> Result<T, Box<dyn std::error::Error>>
where
    F: FnMut() -> Fut,
    Fut: std::future::Future<Output = Result<T, Box<dyn std::error::Error>>>,
{
    retry_connect(what, per_attempt, make).await
}

pub(crate) async fn retry_connect<T, E, F, Fut>(
    what: &str,
    per_attempt: Duration,
    mut make: F,
) -> Result<T, E>
where
    E: std::fmt::Display + From<std::io::Error>,
    F: FnMut() -> Fut,
    Fut: Future<Output = Result<T, E>>,
{
    const MAX_ATTEMPTS: u32 = 5;
    for attempt in 1..=MAX_ATTEMPTS {
        let error = match tokio::time::timeout(per_attempt, make()).await {
            Ok(Ok(v)) => return Ok(v),
            Ok(Err(e)) => e,
            Err(_) => std::io::Error::new(
                std::io::ErrorKind::TimedOut,
                format!("connect timed out after {per_attempt:?}"),
            )
            .into(),
        };
        eprintln!("{what}: connect attempt {attempt}/{MAX_ATTEMPTS} failed: {error}");
        if attempt == MAX_ATTEMPTS {
            return Err(error);
        }
        tokio::time::sleep(Duration::from_millis(200 * u64::from(attempt))).await;
    }
    unreachable!("at least one attempt")
}
