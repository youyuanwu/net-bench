use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;

use bench_common::histogram;
use hdrhistogram::Histogram;
use tokio::sync::Mutex;

pub struct BenchMetrics {
    histograms: Vec<Mutex<Histogram<u64>>>,
    total_requests: AtomicU64,
    pub total_errors: AtomicU64,
}

impl BenchMetrics {
    pub fn new(num_connections: usize) -> Arc<Self> {
        Arc::new(Self {
            histograms: (0..num_connections)
                .map(|_| Mutex::new(histogram()))
                .collect(),
            total_requests: AtomicU64::new(0),
            total_errors: AtomicU64::new(0),
        })
    }

    pub async fn record(&self, conn_id: usize, latency: Duration) {
        let mut hist = self.histograms[conn_id].lock().await;
        if hist.record(latency.as_micros() as u64).is_err() {
            self.record_error();
        } else {
            self.total_requests.fetch_add(1, Ordering::Relaxed);
        }
    }

    pub fn record_error(&self) {
        self.total_errors.fetch_add(1, Ordering::Relaxed);
    }

    pub async fn merged_histogram(&self) -> Histogram<u64> {
        let mut merged = histogram();
        for h in &self.histograms {
            merged.add(&*h.lock().await).expect("merge histograms");
        }
        debug_assert_eq!(merged.len(), self.total_requests.load(Ordering::Relaxed));
        merged
    }
}
