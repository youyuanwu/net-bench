use std::io;
use std::time::Instant;
use tokio::task::JoinHandle;

/// Process-wide values, sampled once even when several queues contribute.
pub struct ResourceSample {
    pub(crate) cpu_seconds: f64,
    pub(crate) peak_rss_kb: u64,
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

pub fn spawn_resource_sampler(
    start: Instant,
    end: Instant,
) -> JoinHandle<io::Result<ResourceSample>> {
    tokio::spawn(async move {
        tokio::time::sleep_until(start.into()).await;
        let before = cpu_seconds()?;
        tokio::time::sleep_until(end.into()).await;
        let cpu_seconds = cpu_seconds()? - before;
        let peak_rss_kb = std::fs::read_to_string("/proc/self/status")?
            .lines()
            .find_map(|s| s.strip_prefix("VmHWM:"))
            .and_then(|s| s.split_whitespace().next()?.parse().ok())
            .ok_or(io::ErrorKind::InvalidData)?;
        Ok(ResourceSample {
            cpu_seconds,
            peak_rss_kb,
        })
    })
}
