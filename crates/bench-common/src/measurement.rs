//! Workloads decide which operations count. Only the final run is serialized.

mod aggregate;
mod diagnostics;
mod resources;

pub use aggregate::{ConnectionMeasurement, RunMeasurement};
pub use diagnostics::{EchoConnection, EchoDiagnostics};
pub use resources::{ResourceSample, spawn_resource_sampler};

use serde::Serialize;

#[derive(Serialize)]
pub struct Measurement {
    pub duration_secs: u64,
    pub payload_bytes: usize,
    pub total_requests: u64,
    pub throughput_rps: f64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub target_rps: Option<f64>,
    latency_us: LatencyStats,
    pub errors: u64,
    cpu_seconds: f64,
    #[serde(skip_serializing_if = "Option::is_none")]
    cpu_us_per_op: Option<f64>,
    peak_rss_kb: u64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub echo_diagnostics: Option<EchoDiagnostics>,
}

#[derive(Serialize)]
struct LatencyStats {
    p50: f64,
    p95: f64,
    p99: f64,
    p999: f64,
    min: f64,
    max: f64,
    avg: f64,
}

impl Measurement {
    pub fn from_run(
        run: RunMeasurement,
        duration_secs: u64,
        payload_bytes: usize,
        target_rps: Option<u64>,
        resources: ResourceSample,
    ) -> Self {
        let ResourceSample {
            cpu_seconds,
            peak_rss_kb,
        } = resources;
        let total_requests = run.completed();
        let errors = run.errors();
        let echo_diagnostics = run.echo_diagnostics();
        let hist = run.latency;
        Self {
            duration_secs,
            payload_bytes,
            total_requests,
            throughput_rps: if duration_secs > 0 {
                total_requests as f64 / duration_secs as f64
            } else {
                0.0
            },
            target_rps: target_rps.map(|rate| rate as f64),
            latency_us: LatencyStats {
                p50: hist.value_at_quantile(0.50) as f64,
                p95: hist.value_at_quantile(0.95) as f64,
                p99: hist.value_at_quantile(0.99) as f64,
                p999: hist.value_at_quantile(0.999) as f64,
                min: hist.min() as f64,
                max: hist.max() as f64,
                avg: hist.mean(),
            },
            errors,
            cpu_seconds,
            cpu_us_per_op: if total_requests > 0 {
                Some(cpu_seconds / total_requests as f64 * 1e6)
            } else {
                None
            },
            peak_rss_kb,
            echo_diagnostics,
        }
    }

    pub fn print_text(&self) {
        println!("Duration:     {}s", self.duration_secs);
        println!("Payload:      {} bytes", self.payload_bytes);
        println!();
        println!("Throughput:   {:.0} req/s", self.throughput_rps);
        if let Some(target) = self.target_rps {
            println!("Target rate:  {target:.0} req/s (open-loop)");
        }
        println!("Latency:");
        println!("  p50:        {:.1} µs", self.latency_us.p50);
        println!("  p95:        {:.1} µs", self.latency_us.p95);
        println!("  p99:        {:.1} µs", self.latency_us.p99);
        println!("  p999:       {:.1} µs", self.latency_us.p999);
        println!("  min:        {:.1} µs", self.latency_us.min);
        println!("  max:        {:.1} µs", self.latency_us.max);
        println!("  avg:        {:.1} µs", self.latency_us.avg);
        println!("Errors:       {}", self.errors);
        println!("CPU time:     {:.2} s", self.cpu_seconds);
        if let Some(cpu_op) = self.cpu_us_per_op {
            println!("CPU/op:       {cpu_op:.3} µs");
        }
        println!("Peak RSS:     {} KB", self.peak_rss_kb);
        if let Some(diagnostics) = &self.echo_diagnostics {
            diagnostics.print_text();
        }
    }
}

#[test]
fn report_distinguishes_offered_rate_from_completed_work() {
    use std::time::Duration;

    let mut run = RunMeasurement::new(1);
    let mut conn = ConnectionMeasurement::new(0);
    conn.record(Duration::from_micros(12)).unwrap();
    conn.record(Duration::from_micros(28)).unwrap();
    run.add(conn).unwrap();
    let report = Measurement::from_run(
        run,
        4,
        64,
        Some(10),
        ResourceSample {
            cpu_seconds: 0.25,
            peak_rss_kb: 1024,
        },
    );
    let data = serde_json::to_value(report).unwrap();
    assert_eq!(data["throughput_rps"], 0.5);
    assert_eq!(data["target_rps"], 10.0);
    assert_eq!(data["cpu_us_per_op"], 125000.0);
    assert_eq!(data["latency_us"]["avg"], 20.0);
    assert!(data.get("echo_diagnostics").is_none());
    let mut run = RunMeasurement::new(1);
    let mut conn = ConnectionMeasurement::new(0);
    conn.record_error();
    run.add(conn).unwrap();
    let empty = Measurement::from_run(
        run,
        4,
        64,
        None,
        ResourceSample {
            cpu_seconds: 0.0,
            peak_rss_kb: 1024,
        },
    );
    let data = serde_json::to_value(empty).unwrap();
    assert_eq!(data["errors"], 1);
    assert!(data.get("target_rps").is_none());
    assert!(data.get("cpu_us_per_op").is_none());
}
