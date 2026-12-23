use hdrhistogram::Histogram;
use serde::Serialize;
use std::io;
use std::time::Instant;
use tokio::task::JoinHandle;

pub fn histogram() -> Histogram<u64> {
    Histogram::new_with_bounds(1, 60_000_000, 3).expect("valid histogram bounds")
}

fn cpu_seconds() -> io::Result<f64> {
    let stat = std::fs::read_to_string("/proc/self/stat")?;
    // Fields 14 and 15 are user and system ticks. The process name can contain ')'.
    let (_, rest) = stat.rsplit_once(')').ok_or(io::ErrorKind::InvalidData)?;
    let mut times = rest.split_whitespace().skip(11);
    let mut ticks = || {
        times
            .next()
            .and_then(|s| s.parse::<u64>().ok())
            .ok_or(io::ErrorKind::InvalidData)
    };
    Ok((ticks()? + ticks()?) as f64 / 100.0)
}

pub fn spawn_resource_sampler(start: Instant, end: Instant) -> JoinHandle<io::Result<(f64, u64)>> {
    tokio::spawn(async move {
        tokio::time::sleep_until(start.into()).await;
        let before = cpu_seconds()?;
        tokio::time::sleep_until(end.into()).await;
        let cpu = cpu_seconds()? - before;
        let rss = std::fs::read_to_string("/proc/self/status")?
            .lines()
            .find_map(|s| s.strip_prefix("VmHWM:"))
            .and_then(|s| s.split_whitespace().next()?.parse().ok())
            .ok_or(io::ErrorKind::InvalidData)?;
        Ok((cpu, rss))
    })
}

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
    pub fn from_histogram(
        hist: &Histogram<u64>,
        duration_secs: u64,
        payload_bytes: usize,
        errors: u64,
        target_rps: Option<u64>,
        (cpu_seconds, peak_rss_kb): (f64, u64),
    ) -> Self {
        let total_requests = hist.len();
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
            cpu_us_per_op: (total_requests > 0).then(|| cpu_seconds / total_requests as f64 * 1e6),
            peak_rss_kb,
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
    }
}

#[test]
fn report_distinguishes_offered_rate_from_completed_work() {
    let mut hist = histogram();
    hist.record(12).unwrap();
    hist.record(28).unwrap();
    let report = Measurement::from_histogram(&hist, 4, 64, 0, Some(10), (0.25, 1024));
    let data = serde_json::to_value(report).unwrap();
    assert_eq!(data["throughput_rps"], 0.5);
    assert_eq!(data["target_rps"], 10.0);
    assert_eq!(data["cpu_us_per_op"], 125000.0);
    assert_eq!(data["latency_us"]["avg"], 20.0);
    let empty = Measurement::from_histogram(&histogram(), 4, 64, 1, None, (0.0, 1024));
    let data = serde_json::to_value(empty).unwrap();
    assert!(data.get("target_rps").is_none());
    assert!(data.get("cpu_us_per_op").is_none());
}
