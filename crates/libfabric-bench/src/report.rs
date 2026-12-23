use crate::{Execution, Options};
use bench_common::Measurement;
use serde::Serialize;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, clap::ValueEnum, Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum PollMode {
    #[default]
    Fd,
    BusyPoll,
}

#[derive(Serialize)]
pub struct BenchResult {
    backend: &'static str,
    completion_mode: PollMode,
    mode: &'static str,
    transport: String,
    connections: usize,
    threads: usize,
    threading: Execution,
    in_flight: usize,
    #[serde(flatten)]
    measurement: Measurement,
}

impl BenchResult {
    pub(crate) fn new(opts: &Options, measurement: Measurement) -> Self {
        Self {
            backend: "libfabric",
            completion_mode: opts.completion_mode,
            mode: "stream-echo",
            transport: opts.transport.clone(),
            connections: opts.connections,
            threads: opts.threads,
            threading: opts.threading,
            in_flight: opts.in_flight,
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
        println!("=== Libfabric Benchmark Results ===");
        println!("Completion:   {:?}", self.completion_mode);
        println!("Mode:         {}", self.mode);
        println!("Transport:    {}", self.transport);
        println!("Connections:  {}", self.connections);
        println!("Threads:      {}", self.threads);
        println!("Threading:    {:?}", self.threading);
        println!("In-flight:    {}", self.in_flight);
        self.measurement.print_text();
    }
}
