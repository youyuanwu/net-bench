//! Libfabric verbs setup and caller-driven progress for stream workloads.

mod echo;

pub use echo::{measure, stream_echo_conn};
use libfabric_io::{
    ByteStream, Fabric, FabricInfo, Listener, SendRecvConfig, Shared, StreamDriver,
};
use std::net::SocketAddr;
use std::time::Duration;
use tokio::task::JoinSet;

pub type Result<T = ()> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;
pub const SETUP: Duration = Duration::from_secs(5);
pub const DRAIN: Duration = Duration::from_secs(5);

pub type Stream = ByteStream<Shared>;
type Connection = (Stream, StreamDriver<Shared>);
pub type BenchResult = bench_common::BenchResult<PollMode>;

#[derive(Clone, Copy, Debug, PartialEq, Eq, clap::ValueEnum, serde::Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum PollMode {
    Fd,
    BusyPoll,
}

#[derive(clap::Args)]
pub struct Options {
    #[arg(long, default_value = "stream-echo", value_parser = ["stream-echo", "rh2"])]
    pub mode: String,
    #[arg(long, default_value = "build/certs/cert.pem")]
    pub cert: std::path::PathBuf,
    #[arg(long, default_value = "read-ring", value_parser = ["send-recv", "read-ring", "credit-ring"])]
    pub transport: String,
    #[arg(long, value_enum, default_value = "fd")]
    pub completion_mode: PollMode,
    /// The verbs domain on the requested interface (e.g. rxe0).
    #[arg(long)]
    device: String,
    #[arg(long, default_value_t = 1)]
    pub threads: usize,
    #[arg(long, default_value_t = 1)]
    pub connections: usize,
    #[arg(long, default_value_t = 4)]
    pub in_flight: usize,
    #[arg(long, default_value_t = 64)]
    pub payload: usize,
    #[arg(long)]
    ring_max_msg: Option<usize>,
    #[arg(long)]
    ring_queue_depth: Option<usize>,
    /// Require the dedicated read-ring notification window, excluding token and FIN.
    #[arg(long)]
    ring_recv_window: Option<u16>,
}

impl Options {
    pub fn report(&self, measurement: bench_common::Measurement) -> BenchResult {
        let mut result = BenchResult::new(
            "libfabric",
            &self.mode,
            &self.transport,
            self.connections,
            self.threads,
            self.in_flight,
            measurement,
        );
        result.completion_mode = Some(self.completion_mode);
        result.threading = Some("shared");
        if self.mode == "rh2" {
            result.tls_shutdown = Some("unobserved");
        }
        result
    }

    pub fn validate(&self) -> Result {
        if self.threads == 0 || self.connections == 0 || self.in_flight == 0 || self.payload == 0 {
            return Err("threads, connections, in-flight and payload must be positive".into());
        }
        if self.transport == "send-recv" {
            self.send_recv_config()?;
        }
        if self.ring_recv_window.is_some_and(|window| {
            self.transport != "read-ring" || window != libfabric_io::READ_RING_WINDOW
        }) {
            return Err("unsupported libfabric read-ring notification window".into());
        }
        let limits = match self.transport.as_str() {
            "read-ring" => Some((4096, 43)),
            "credit-ring" => Some((65536, 8)),
            _ => None,
        };
        if self
            .ring_max_msg
            .is_some_and(|n| Some(n) != limits.map(|l| l.0))
            || self
                .ring_queue_depth
                .is_some_and(|n| Some(n) != limits.map(|l| l.1))
        {
            return Err(
                "unsupported ring limits: read-ring uses 4096/43, credit-ring uses 65536/8".into(),
            );
        }
        Ok(())
    }

    pub fn fabric(&self, addr: SocketAddr, listen: bool) -> Result<Fabric> {
        let discover = match (listen, self.transport.as_str()) {
            (true, "send-recv") => FabricInfo::for_listen,
            (false, "send-recv") => FabricInfo::for_connect,
            (true, _) => FabricInfo::for_listen_rma,
            (false, _) => FabricInfo::for_connect_rma,
        };
        let info = discover(addr)?
            .into_iter()
            .find(|info| {
                info.provider_name() == c"verbs"
                    && info.domain_name().to_bytes() == self.device.as_bytes()
            })
            .ok_or_else(|| format!("no verbs provider for {addr} on {}", self.device))?;
        eprintln!(
            "libfabric verbs on {} ({}, {:?})",
            self.device, self.transport, self.completion_mode
        );
        Ok(info.open()?)
    }

    pub fn fd(&self) -> bool {
        self.completion_mode == PollMode::Fd
    }

    fn send_recv_config(&self) -> libfabric_io::Result<SendRecvConfig> {
        let mut config = SendRecvConfig::for_depth(self.in_flight)?;
        if self.mode == "stream-echo" {
            let size = self.payload.min(config.send.buffer_size);
            config.send.buffer_size = size;
            config.recv.buffer_size = size;
        }
        Ok(config)
    }

    pub fn connect(&self, fabric: &Fabric, tasks: &mut JoinSet<Result>) -> Result<Stream> {
        let connection = match (self.transport.as_str(), self.fd()) {
            ("read-ring", true) => fabric.connect_read_ring_fd(SETUP)?,
            ("read-ring", false) => fabric.connect_read_ring(SETUP)?,
            ("send-recv", true) => fabric.connect_stream_fd(SETUP, self.send_recv_config()?)?,
            ("send-recv", false) => fabric.connect_stream(SETUP, self.send_recv_config()?)?,
            ("credit-ring", true) => fabric.connect_fd(SETUP)?.into_shared_credit_ring()?,
            ("credit-ring", false) => fabric.connect(SETUP)?.into_shared_credit_ring()?,
            _ => return Err("unsupported libfabric stream".into()),
        };
        Ok(self.start(connection, tasks))
    }

    pub fn accept(&self, listener: &mut Listener, tasks: &mut JoinSet<Result>) -> Result<Stream> {
        let connection = match (self.transport.as_str(), self.fd()) {
            ("read-ring", true) => listener.accept_read_ring_fd(SETUP)?,
            ("read-ring", false) => listener.accept_read_ring(SETUP)?,
            ("send-recv", true) => listener.accept_stream_fd(SETUP, self.send_recv_config()?)?,
            ("send-recv", false) => listener.accept_stream(SETUP, self.send_recv_config()?)?,
            ("credit-ring", true) => listener.accept_fd(SETUP)?.into_shared_credit_ring()?,
            ("credit-ring", false) => listener.accept(SETUP)?.into_shared_credit_ring()?,
            _ => return Err("unsupported libfabric stream".into()),
        };
        Ok(self.start(connection, tasks))
    }

    fn start(&self, (stream, driver): Connection, tasks: &mut JoinSet<Result>) -> Stream {
        tasks.spawn(drive(driver, self.fd()));
        stream
    }
}

async fn drive(driver: StreamDriver<Shared>, fd: bool) -> Result {
    if fd {
        driver.run_tokio().await?;
    } else {
        driver.run().await?;
    }
    Ok(())
}

pub async fn drain(tasks: &mut JoinSet<Result>) -> Result {
    while let Some(done) = tasks.join_next().await {
        done??;
    }
    Ok(())
}

pub fn run(opts: &Options, work: impl Future<Output = Result>) -> Result {
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(opts.threads)
        .enable_all()
        .build()?;
    runtime.block_on(work)
}
