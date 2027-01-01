//! Synchronized load and reporting for queue-local userspace TCP clients.

use crate::echo::{EchoConfig, merge_connections, stream_client_conn, stream_echo_conn};
use crate::load::{RateSchedule, per_conn_rate};
use crate::{
    BenchResult, ClientArgs, Measurement, ResourceSample, RunMeasurement, grpc,
    spawn_resource_sampler,
};
use openssl::ssl::SslAcceptor;
use std::io;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::num::{NonZeroU64, NonZeroUsize};
use std::path::PathBuf;
use std::sync::{Arc, OnceLock, mpsc};
use std::time::{Duration, Instant};
use tokio::io::{AsyncRead, AsyncWrite, AsyncWriteExt};
use tokio::sync::Barrier;
use tokio::task::JoinSet;

#[derive(Clone, Copy, Debug, Default, PartialEq, clap::ValueEnum)]
pub enum Mode {
    #[default]
    Echo,
    /// TLS gRPC, matching the kernel TCP mode.
    #[value(name = "tcp")]
    Grpc,
}

#[derive(clap::Parser)]
pub struct ServerArgs {
    #[arg(long, value_enum, default_value = "echo")]
    mode: Mode,
    #[arg(long, default_value = "build/certs/cert.pem")]
    pub cert: PathBuf,
    #[arg(long, default_value = "build/certs/key.pem")]
    pub key: PathBuf,
}

impl ServerArgs {
    pub fn server(&self) -> io::Result<Server> {
        let tls = (self.mode == Mode::Grpc)
            .then(|| grpc::build_acceptor(&self.cert, &self.key))
            .transpose()?;
        Ok(Server(tls))
    }
}

#[derive(Clone, Default)]
pub struct Server(Option<SslAcceptor>);

impl Server {
    pub async fn serve(self, mut stream: impl AsyncRead + AsyncWrite + Unpin) -> io::Result<()> {
        if let Some(tls) = self.0 {
            grpc::serve(stream, tls).await
        } else {
            stream_echo_conn(&mut stream).await?;
            stream.shutdown().await
        }
    }
}

#[derive(clap::Args)]
pub struct Load {
    #[arg(long, value_enum, default_value = "echo")]
    pub mode: Mode,
    #[arg(long, default_value = "build/certs/cert.pem")]
    pub cert: PathBuf,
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
    #[command(flatten)]
    pub client: ClientArgs,
}

impl Load {
    pub fn validate_peer(&self, bind: Ipv4Addr) -> io::Result<()> {
        self.client.validate_workload(self.mode == Mode::Echo)?;
        let peer = *self.connect.ip();
        if self.connect.port() == 0 || peer == bind || peer.octets()[..3] != bind.octets()[..3] {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "--connect requires a distinct peer on the data /24 and a nonzero port",
            ));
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
    queue: usize,
    results: RunMeasurement,
    resources: Option<ResourceSample>,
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
        let rate = per_conn_rate(
            load.client.target_rps.map(NonZeroU64::get),
            load.connections.get(),
        );
        let (results, sampler) = match load.mode {
            Mode::Grpc => {
                let clients =
                    grpc::QueueClients::connect(streams, load.connect.into(), &load.cert).await?;
                let (start, end, sampler) = self.window(queue).await;
                let schedule =
                    rate.map(|r| RateSchedule::new(r, start - Duration::from_secs(load.warmup)));
                (
                    clients
                        .measure(
                            load.payload.get(),
                            load.in_flight.get(),
                            start,
                            end,
                            schedule,
                        )
                        .await?,
                    sampler,
                )
            }
            Mode::Echo => {
                let payload: Arc<[u8]> = vec![b'x'; load.payload.get()].into();
                let (start, end, sampler) = self.window(queue).await;
                let config = EchoConfig {
                    depth: load.in_flight.get(),
                    start,
                    end,
                    rate,
                    diagnostics: load.client.echo_diagnostics,
                };
                let mut tasks = JoinSet::new();
                for (id, stream) in streams.into_iter().enumerate() {
                    tasks.spawn_local(stream_client_conn(id, stream, payload.clone(), config));
                }
                (merge_connections(tasks).await?, sampler)
            }
        };
        let resources = match sampler {
            Some(sampler) => Some(sampler.await??),
            None => None,
        };
        self.ready.wait().await;
        Ok(Sample {
            queue,
            results,
            resources,
        })
    }

    async fn window(
        &self,
        queue: usize,
    ) -> (
        Instant,
        Instant,
        Option<tokio::task::JoinHandle<io::Result<ResourceSample>>>,
    ) {
        let load = &self.load;
        self.ready.wait().await;
        let start = *self
            .start
            .get_or_init(|| Instant::now() + Duration::from_secs(load.warmup));
        let end = start + Duration::from_secs(load.duration.get());
        // The sampler measures the entire process, not the calling worker.
        let sampler = (queue == 0).then(|| spawn_resource_sampler(start, end));
        (start, end, sampler)
    }

    pub fn combine(
        &self,
        flavor: &'static str,
        samples: mpsc::Receiver<Sample>,
    ) -> io::Result<BenchResult> {
        let load = &self.load;
        let connections = load.connections.get();
        let mut merged = RunMeasurement::new(connections);
        let mut resources = None;
        for _ in 0..self.workers {
            let sample = samples.recv().map_err(io::Error::other)?;
            // Workers can finish in any order. Earlier queues get the remainder.
            let first = sample.queue * (connections / self.workers)
                + sample.queue.min(connections % self.workers);
            merged.merge_queue(first, sample.results)?;
            if sample.resources.is_some() {
                resources = sample.resources;
            }
        }
        let mut row = BenchResult::new(
            flavor,
            match load.mode {
                Mode::Echo => "echo",
                Mode::Grpc => "tcp",
            },
            "tcp",
            load.connections.get(),
            self.workers,
            load.in_flight.get(),
            Measurement::from_run(
                merged,
                load.duration.get(),
                load.payload.get(),
                load.client.target_rps.map(NonZeroU64::get),
                resources.ok_or_else(|| io::Error::other("Missing client resource sample"))?,
            ),
        );
        row.flavor = Some(flavor);
        if load.mode == Mode::Grpc {
            row.tls_shutdown = Some("unobserved");
        }
        Ok(row)
    }
}

#[test]
fn merges_queue_histograms_with_one_process_sample() -> Result<(), Box<dyn std::error::Error>> {
    let group = Group::new(
        Load {
            mode: Mode::Echo,
            cert: PathBuf::new(),
            connect: "192.0.2.4:50051".parse()?,
            connections: 3.try_into()?,
            in_flight: 4.try_into()?,
            payload: 64.try_into()?,
            warmup: 0,
            duration: 2.try_into()?,
            client: ClientArgs {
                echo_diagnostics: true,
                ..Default::default()
            },
        },
        2,
    );
    assert_eq!((group.connections(0), group.connections(1)), (2, 1));
    let (send, receive) = mpsc::channel();
    for (queue, latency, count) in [(1, 800, 1), (0, 100, 9)] {
        let mut results = RunMeasurement::new(group.connections(queue));
        for id in 0..group.connections(queue) {
            let mut sample = crate::ConnectionMeasurement::echo::<true>(id);
            sample.observe_outstanding(1 + id);
            for _ in (id..count).step_by(group.connections(queue)) {
                sample.record(Duration::from_micros(latency))?;
            }
            results.add(sample)?;
        }
        let resources = (queue == 0).then_some(ResourceSample {
            cpu_seconds: 3.5,
            peak_rss_kb: 2048,
        });
        send.send(Sample {
            queue,
            results,
            resources,
        })?;
    }
    drop(send);
    let row = serde_json::to_value(group.combine("dpdk", receive)?)?;
    assert_eq!(row["backend"], "dpdk");
    assert_eq!(row["flavor"], "dpdk");
    assert!(row.get("completion_mode").is_none());
    assert_eq!(row["throughput_rps"], 5.0);
    assert_eq!(row["latency_us"]["p50"], 100.0);
    assert_eq!(row["latency_us"]["p99"], 800.0);
    assert_eq!(row["cpu_seconds"], 3.5);
    let diagnostics = &row["echo_diagnostics"];
    let connections = &diagnostics["connections"];
    assert_eq!(connections[0]["completed"], 5);
    assert_eq!(connections[1]["completed"], 4);
    assert_eq!(connections[2]["completed"], 1);
    assert_eq!(diagnostics["jain_fairness"], 100.0 / 126.0);
    Ok(())
}
