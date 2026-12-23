use bench_common::Measurement;
use serde::Serialize;

#[derive(Serialize)]
pub struct BenchResult {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub api_version: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub completion_mode: Option<crate::streams::PollMode>,
    /// A successful RDMA drain cannot attest to the TLS peer's close_notify.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tls_shutdown: Option<&'static str>,
    mode: String,
    transport: String,
    connections: usize,
    threads: usize,
    in_flight: usize,
    #[serde(flatten)]
    pub measurement: Measurement,
}

impl BenchResult {
    pub fn new(
        mode: &str,
        transport: &str,
        connections: usize,
        threads: usize,
        in_flight: usize,
        measurement: Measurement,
    ) -> Self {
        Self {
            api_version: None,
            completion_mode: None,
            tls_shutdown: None,
            mode: mode.to_string(),
            transport: transport.to_string(),
            connections,
            threads,
            in_flight,
            measurement,
        }
    }

    pub fn print(&self, format: &str) {
        if format == "json" {
            println!(
                "{}",
                serde_json::to_string_pretty(self).expect("serialize JSON")
            );
            return;
        }
        if let Some(version) = self.api_version {
            println!("RDMA API:     {version}");
        }
        if let Some(mode) = self.completion_mode {
            println!("Completion:   {mode:?}");
        }
        if let Some(outcome) = self.tls_shutdown {
            println!("TLS shutdown: {outcome}");
        }
        println!("=== RDMA Benchmark Results ===");
        println!("Mode:         {}", self.mode);
        println!("Transport:    {}", self.transport);
        println!("Connections:  {}", self.connections);
        println!("Threads:      {}", self.threads);
        println!("In-flight:    {}", self.in_flight);
        self.measurement.print_text();
    }
}
