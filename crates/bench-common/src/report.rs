use crate::Measurement;
use serde::Serialize;
use std::fmt::Debug;
use std::io;
use std::num::{NonZeroU32, NonZeroU64};

#[derive(Clone, Copy, Debug, Default, clap::ValueEnum)]
pub enum Report {
    #[default]
    Text,
    Json,
}

#[derive(Clone, Copy, Debug, Default, clap::Args)]
pub struct ClientArgs {
    /// Total offered requests per second, divided across connections.
    #[arg(long)]
    pub target_rps: Option<NonZeroU64>,
    /// Record per-connection echo reply gaps, peak depth and fairness.
    #[arg(long, action = clap::ArgAction::Set, num_args = 0..=1, default_missing_value = "true", default_value_t = false)]
    pub echo_diagnostics: bool,
    #[arg(long, value_enum, default_value = "text")]
    pub report: Report,
}

impl ClientArgs {
    pub fn validate_workload(&self, echo: bool) -> io::Result<()> {
        if self.echo_diagnostics && !echo {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "--echo-diagnostics requires echo",
            ));
        }
        Ok(())
    }
}

/// Completion modes remain typed by the transport that supports them.
#[derive(Serialize)]
pub struct BenchResult<C = ()> {
    result_version: u8,
    backend: &'static str,
    mode: String,
    transport: String,
    connections: usize,
    threads: usize,
    in_flight: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub flavor: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub threading: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub api_version: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub completion_mode: Option<C>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub idle_poll_threshold: Option<NonZeroU32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tls_shutdown: Option<&'static str>,
    #[serde(flatten)]
    pub measurement: Measurement,
}

impl<C: Serialize + Debug> BenchResult<C> {
    pub fn new(
        backend: &'static str,
        mode: &str,
        transport: &str,
        connections: usize,
        threads: usize,
        in_flight: usize,
        measurement: Measurement,
    ) -> Self {
        Self {
            result_version: 1,
            backend,
            mode: mode.to_owned(),
            transport: transport.to_owned(),
            connections,
            threads,
            in_flight,
            flavor: None,
            threading: None,
            api_version: None,
            completion_mode: None,
            idle_poll_threshold: None,
            tls_shutdown: None,
            measurement,
        }
    }

    pub fn print(&self, format: Report) -> io::Result<()> {
        if matches!(format, Report::Json) {
            println!("{}", serde_json::to_string(self)?);
            return Ok(());
        }
        println!("Backend:      {}", self.backend);
        if let Some(version) = self.api_version {
            println!("RDMA API:     {version}");
        }
        if let Some(mode) = &self.completion_mode {
            println!("Completion:   {mode:?}");
        }
        if let Some(threshold) = self.idle_poll_threshold {
            println!("Idle polls:   {threshold}");
        }
        if let Some(outcome) = self.tls_shutdown {
            println!("TLS shutdown: {outcome}");
        }
        println!("Mode:         {}", self.mode);
        println!("Transport:    {}", self.transport);
        println!("Connections:  {}", self.connections);
        println!("Threads:      {}", self.threads);
        if let Some(threading) = self.threading {
            println!("Threading:    {threading}");
        }
        println!("In-flight:    {}", self.in_flight);
        self.measurement.print_text();
        Ok(())
    }
}
