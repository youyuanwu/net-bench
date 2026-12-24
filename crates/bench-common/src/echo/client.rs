//! Synchronized load and reporting for queue-local userspace TCP clients.

use super::{merge_connections, stream_client_conn};
use crate::load::per_conn_rate;
use crate::{Measurement, histogram, spawn_resource_sampler};
use hdrhistogram::Histogram;
use serde::Serialize;
use std::io;
use std::net::SocketAddrV4;
use std::num::{NonZeroU64, NonZeroUsize};
use std::sync::{Arc, OnceLock, mpsc};
use std::time::{Duration, Instant};
use tokio::io::{AsyncRead, AsyncWrite};
use tokio::sync::Barrier;
use tokio::task::JoinSet;

#[derive(Clone, Copy, clap::ValueEnum)]
pub enum Report {
    Text,
    Json,
}

#[derive(clap::Args)]
pub struct Load {
    #[arg(long)]
    pub connect: SocketAddrV4,
    #[arg(long)]
    pub connections: NonZeroUsize,
    #[arg(long)]
    pub in_flight: NonZeroUsize,
    #[arg(long)]
    pub payload: NonZeroUsize,
    #[arg(long)]
    pub warmup: u64,
    #[arg(long)]
    pub duration: NonZeroU64,
    #[arg(long)]
    pub target_rps: Option<NonZeroU64>,
}

#[derive(Serialize)]
pub struct ResultRow {
    mode: &'static str,
    transport: &'static str,
    flavor: &'static str,
    connections: usize,
    threads: usize,
    in_flight: usize,
    #[serde(flatten)]
    pub measurement: Measurement,
}

impl ResultRow {
    pub fn print(&self, report: Report) -> io::Result<()> {
        match report {
            Report::Text => self.measurement.print_text(),
            Report::Json => println!("{}", serde_json::to_string(self)?),
        }
        Ok(())
    }
}

pub struct Group {
    pub load: Load,
    workers: usize,
    ready: Barrier,
    start: OnceLock<Instant>,
}

pub struct Sample {
    hist: Histogram<u64>,
    resources: Option<(f64, u64)>,
}

impl Group {
    pub fn new(load: Load, workers: usize) -> Self {
        Self {
            load,
            workers,
            ready: Barrier::new(workers),
            start: OnceLock::new(),
        }
    }

    pub fn connections(&self, queue: usize) -> usize {
        let connections = self.load.connections.get();
        connections / self.workers + usize::from(queue < connections % self.workers)
    }

    pub async fn measure(
        &self,
        queue: usize,
        streams: Vec<impl AsyncRead + AsyncWrite + Unpin + 'static>,
    ) -> io::Result<Sample> {
        let load = &self.load;
        let payload: Arc<[u8]> = vec![b'x'; load.payload.get()].into();
        let rate = per_conn_rate(load.target_rps.map(NonZeroU64::get), load.connections.get());
        self.ready.wait().await;
        let start = *self
            .start
            .get_or_init(|| Instant::now() + Duration::from_secs(load.warmup));
        let end = start + Duration::from_secs(load.duration.get());
        // The sampler measures the entire process, not the calling worker.
        let sampler = (queue == 0).then(|| spawn_resource_sampler(start, end));
        let mut tasks = JoinSet::new();
        for stream in streams {
            tasks.spawn_local(stream_client_conn(
                stream,
                payload.clone(),
                load.in_flight.get(),
                start,
                end,
                rate,
            ));
        }
        let hist = merge_connections(tasks).await?;
        let resources = match sampler {
            Some(sampler) => Some(sampler.await??),
            None => None,
        };
        self.ready.wait().await;
        Ok(Sample { hist, resources })
    }

    pub fn combine(
        &self,
        flavor: &'static str,
        samples: mpsc::Receiver<Sample>,
    ) -> io::Result<ResultRow> {
        let load = &self.load;
        let mut hist = histogram();
        let mut resources = None;
        for _ in 0..self.workers {
            let sample = samples.recv().map_err(io::Error::other)?;
            hist.add(&sample.hist).map_err(io::Error::other)?;
            if sample.resources.is_some() {
                resources = sample.resources;
            }
        }
        Ok(ResultRow {
            mode: "echo",
            transport: "tcp",
            flavor,
            connections: load.connections.get(),
            threads: self.workers,
            in_flight: load.in_flight.get(),
            measurement: Measurement::from_histogram(
                &hist,
                load.duration.get(),
                load.payload.get(),
                0,
                load.target_rps.map(NonZeroU64::get),
                resources.ok_or_else(|| io::Error::other("Missing client resource sample"))?,
            ),
        })
    }
}

#[test]
fn merges_queue_histograms_with_one_process_sample() -> Result<(), Box<dyn std::error::Error>> {
    let group = Group::new(
        Load {
            connect: "192.0.2.4:50051".parse()?,
            connections: 3.try_into()?,
            in_flight: 4.try_into()?,
            payload: 64.try_into()?,
            warmup: 0,
            duration: 2.try_into()?,
            target_rps: None,
        },
        2,
    );
    assert_eq!((group.connections(0), group.connections(1)), (2, 1));
    let (send, receive) = mpsc::channel();
    for (latency, count, resources) in [(800, 1, None), (100, 9, Some((3.5, 2048)))] {
        let mut hist = histogram();
        hist.record_n(latency, count)?;
        send.send(Sample { hist, resources })?;
    }
    drop(send);
    let row = serde_json::to_value(group.combine("dpdk-both", receive)?)?;
    assert_eq!(row["throughput_rps"], 5.0);
    assert_eq!(row["latency_us"]["p50"], 100.0);
    assert_eq!(row["latency_us"]["p99"], 800.0);
    assert_eq!(row["cpu_seconds"], 3.5);
    Ok(())
}
