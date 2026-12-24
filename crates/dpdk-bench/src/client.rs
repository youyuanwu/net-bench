use bench_common::echo::{merge_connections, stream_client_conn};
use bench_common::load::per_conn_rate;
use bench_common::{Measurement, histogram, spawn_resource_sampler};
use clap::{Parser, ValueEnum};
use dpdk_net::api::Errno;
use dpdk_net::api::rte::eth::{EthDev, RSS_KEY_40, rss_hf};
use dpdk_net::runtime::{ReactorHandle, RssProfile, RssSnapshot};
use dpdk_net::socket::TcpStream;
use dpdk_net_bench::{DeviceArgs, check_vf};
use dpdk_net_util::{ArpQueue, DpdkApp};
use hdrhistogram::Histogram;
use serde::Serialize;
use std::ffi::CStr;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::num::{NonZeroU64, NonZeroUsize};
use std::sync::{Arc, OnceLock, mpsc};
use std::time::{Duration, Instant};
use tokio::sync::Barrier;
use tokio::task::JoinSet;
use tokio_util::compat::FuturesAsyncReadCompatExt;

#[derive(Clone, Copy, ValueEnum)]
enum Report {
    Text,
    Json,
}

#[derive(Parser)]
#[command(about = "DPDK TCP echo client for a dedicated Azure data NIC")]
struct Args {
    #[command(flatten)]
    device: DeviceArgs,
    /// Local private data address.
    #[arg(long)]
    bind: Ipv4Addr,
    #[command(flatten)]
    load: Load,
    #[arg(long, value_enum, default_value = "text")]
    report: Report,
}

#[derive(clap::Args)]
struct Load {
    #[arg(long)]
    connect: SocketAddrV4,
    #[arg(long)]
    connections: NonZeroUsize,
    #[arg(long)]
    in_flight: NonZeroUsize,
    #[arg(long)]
    payload: NonZeroUsize,
    #[arg(long)]
    warmup: u64,
    #[arg(long)]
    duration: NonZeroU64,
    #[arg(long)]
    target_rps: Option<NonZeroU64>,
}

#[derive(Serialize)]
struct ResultRow {
    mode: &'static str,
    transport: &'static str,
    flavor: &'static str,
    connections: usize,
    threads: usize,
    in_flight: usize,
    #[serde(flatten)]
    measurement: Measurement,
}

struct Group {
    load: Load,
    workers: usize,
    ready: Barrier,
    start: OnceLock<Instant>,
}

impl Group {
    fn new(load: Load, workers: usize) -> Self {
        Self {
            load,
            workers,
            ready: Barrier::new(workers),
            start: OnceLock::new(),
        }
    }
}

struct Sample {
    hist: Histogram<u64>,
    resources: Option<(f64, u64)>,
}

async fn measure(handle: &ReactorHandle, group: &Group, queue: u16) -> dpdk_net::Result<Sample> {
    let load = &group.load;
    let connections = load.connections.get();
    let depth = load.in_flight.get();
    let count =
        connections / group.workers + usize::from(usize::from(queue) < connections % group.workers);
    let mut streams = Vec::with_capacity(count);
    for _ in 0..count {
        let stream = TcpStream::connect(
            handle,
            (*load.connect.ip()).into(),
            load.connect.port(),
            0,
            65536,
            65536,
        )?;
        tokio::time::timeout(Duration::from_secs(30), stream.wait_connected())
            .await?
            .map_err(|()| format!("DPDK TCP connection to {} failed", load.connect))?;
        stream.set_nodelay(true)?;
        streams.push(stream.compat());
    }
    let payload: Arc<[u8]> = vec![b'x'; load.payload.get()].into();
    let target = load.target_rps.map(NonZeroU64::get);
    let rate = per_conn_rate(target, connections);
    eprintln!("DPDK client ready: queue_id={queue} connections={count}");
    group.ready.wait().await;
    let start = *group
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
            depth,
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
    group.ready.wait().await;
    Ok(Sample { hist, resources })
}

fn combine(group: &Group, samples: mpsc::Receiver<Sample>) -> dpdk_net::Result<ResultRow> {
    let load = &group.load;
    let mut hist = histogram();
    let mut resources = None;
    for _ in 0..group.workers {
        let sample = samples.recv()?;
        hist.add(&sample.hist)?;
        if sample.resources.is_some() {
            resources = sample.resources;
        }
    }
    Ok(ResultRow {
        mode: "echo",
        transport: "tcp",
        flavor: "dpdk-both",
        connections: load.connections.get(),
        threads: group.workers,
        in_flight: load.in_flight.get(),
        measurement: Measurement::from_histogram(
            &hist,
            load.duration.get(),
            load.payload.get(),
            0,
            load.target_rps.map(NonZeroU64::get),
            resources.ok_or("Missing client resource sample")?,
        ),
    })
}

fn validate_netvsc_rss(rss: &RssSnapshot) -> dpdk_net::api::Result<()> {
    // MANA uses ordered RX work queues, not an arbitrary copy of the NetVSC RETA.
    let queues = usize::from(rss.queues);
    if !queues.is_power_of_two()
        || queues > rss.reta.len()
        || rss.flags != rss_hf::NONFRAG_IPV4_TCP
        || rss.key != RSS_KEY_40
        || rss.reta.len() != 128
        || rss
            .reta
            .iter()
            .enumerate()
            .any(|(i, &queue)| usize::from(queue) != i % queues)
    {
        return Err(Errno::EOPNOTSUPP);
    }
    Ok(())
}

fn mana_tcp_rss(vf: u16) -> RssProfile {
    RssProfile::new(c"net_netvsc").with_validator(move |rss| {
        validate_netvsc_rss(rss)?;
        let vf = EthDev::new(vf);
        let info = vf.info()?;
        // SAFETY: DPDK owns the nul-terminated PMD name for the probed port.
        if info.driver_name.is_null()
            || unsafe { CStr::from_ptr(info.driver_name) } != c"net_mana"
            || info.nb_rx_queues != rss.queues
            || vf.mac_addr()?.addr_bytes != EthDev::new(rss.port).mac_addr()?.addr_bytes
        {
            return Err(Errno::EOPNOTSUPP);
        }
        let (flags, key) = vf.rss_hash_conf()?;
        if flags != rss.flags || key != rss.key {
            return Err(Errno::EOPNOTSUPP);
        }
        Ok(())
    })
}

fn main() -> dpdk_net::Result<()> {
    let args = Args::parse();
    let workers = args.device.cores.len();
    let peer = *args.load.connect.ip();
    if args.load.connect.port() == 0
        || peer == args.bind
        || peer.octets()[..3] != args.bind.octets()[..3]
    {
        return Err("--connect requires a distinct peer on the data /24 and a nonzero port".into());
    }
    let port = args.device.init(args.bind)?;
    let vf = port.vf;
    let mut app = DpdkApp::new()
        .eth_dev(port.id)
        .ip(args.bind)
        .gateway(args.device.gateway)
        .enable_time();
    if workers > 1 {
        let vf = vf.ok_or("Multi-queue DPDK clients require NetVSC/MANA")?;
        app = app
            .arp_queue(ArpQueue::Last)
            .tcp_active_open_rss(mana_tcp_rss(vf));
    }
    let group = Arc::new(Group::new(args.load, workers));
    let shared = group.clone();
    let (send, receive) = mpsc::channel();
    app.run(move |ctx| {
        let group = shared.clone();
        let send = send.clone();
        async move {
            let sample = measure(&ctx.reactor, &group, ctx.queue_id)
                .await
                .expect("DPDK echo client failed");
            if ctx.queue_id == 0 {
                check_vf(vf).expect("MANA VF counters");
            }
            send.send(sample).expect("client collector dropped");
        }
    });
    let row = combine(&group, receive)?;
    match args.report {
        Report::Text => row.measurement.print_text(),
        Report::Json => println!("{}", serde_json::to_string(&row)?),
    }
    Ok(())
}

#[test]
fn netvsc_requires_round_robin_tcp_rss_across_all_queues() {
    let rss = RssSnapshot {
        port: 0,
        queues: 2,
        flags: rss_hf::NONFRAG_IPV4_TCP,
        key: RSS_KEY_40.to_vec(),
        reta: [0, 1].repeat(64),
    };
    for queues in [2, 4, 8] {
        let mut config = rss.clone();
        config.queues = queues;
        config.reta = (0..queues).cycle().take(128).collect();
        assert!(validate_netvsc_rss(&config).is_ok());
        config.reta.swap(126, 127);
        assert!(validate_netvsc_rss(&config).is_err());
    }
    let mut wrong = rss.clone();
    wrong.queues = 3;
    wrong.reta = (0..3).cycle().take(128).collect();
    assert!(validate_netvsc_rss(&wrong).is_err());
    let mut wrong = rss.clone();
    wrong.reta.truncate(64);
    assert!(validate_netvsc_rss(&wrong).is_err());
    let mut wrong = rss.clone();
    wrong.key[1] ^= 1;
    assert!(validate_netvsc_rss(&wrong).is_err());
    let mut wrong = rss.clone();
    wrong.flags |= rss_hf::NONFRAG_IPV4_UDP;
    assert!(validate_netvsc_rss(&wrong).is_err());
    assert!(validate_netvsc_rss(&RssSnapshot { queues: 4, ..rss }).is_err());
}

#[test]
fn merges_queue_histograms_with_one_process_sample() -> dpdk_net::Result<()> {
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
    let (send, receive) = mpsc::channel();
    for (latency, count, resources) in [(800, 1, None), (100, 9, Some((3.5, 2048)))] {
        let mut hist = histogram();
        hist.record_n(latency, count)?;
        send.send(Sample { hist, resources })?;
    }
    drop(send);
    let row = serde_json::to_value(combine(&group, receive)?)?;
    assert_eq!(row["throughput_rps"], 5.0);
    assert_eq!(row["latency_us"]["p50"], 100.0);
    assert_eq!(row["latency_us"]["p99"], 800.0);
    assert_eq!(row["cpu_seconds"], 3.5);
    Ok(())
}

#[test]
fn ring_client_measures_pipelined_echo() -> dpdk_net::Result<()> {
    use dpdk_net::api::rte::eal::EalBuilder;
    use std::sync::atomic::AtomicUsize;
    use tokio_util::sync::CancellationToken;

    let status = std::fs::read_to_string("/proc/thread-self/status")?;
    let cpu = status
        .lines()
        .find_map(|line| line.strip_prefix("Cpus_allowed_list:"))
        .and_then(|list| list.trim().split([',', '-']).next())
        .ok_or("no CPU available")?;
    let _eal = EalBuilder::new()
        .no_huge()
        .no_pci()
        .arg("--no-shconf")
        .arg("--no-telemetry")
        .arg(format!("--lcores=0@{cpu}"))
        .vdev("net_ring0")
        .init()?;
    let load = Load {
        connect: "192.0.2.4:50051".parse()?,
        connections: 2.try_into()?,
        in_flight: 4.try_into()?,
        payload: 64.try_into()?,
        warmup: 0,
        duration: 1.try_into()?,
        target_rps: None,
    };
    let group = Arc::new(Group::new(load, 1));
    let shared = group.clone();
    let (send, receive) = mpsc::channel();
    DpdkApp::new()
        .ip(*group.load.connect.ip())
        .gateway(Ipv4Addr::new(192, 0, 2, 1))
        .mbufs_per_queue(1024)
        .descriptors(128, 128)
        .enable_time()
        .run(move |ctx| {
            let handle = ctx.reactor.clone();
            let group = shared.clone();
            let send = send.clone();
            async move {
                let stop = CancellationToken::new();
                let server = dpdk_net_bench::serve(
                    ctx,
                    group.load.connect,
                    Arc::new(AtomicUsize::new(1)),
                    stop.clone(),
                );
                let client = async {
                    let result = measure(&handle, &group, 0).await;
                    stop.cancel();
                    result
                };
                let (_, sample) = tokio::try_join!(biased; server, client).unwrap();
                send.send(sample).unwrap();
            }
        });
    let row = combine(&group, receive)?;
    assert!(row.measurement.total_requests > 0);
    assert_eq!(row.measurement.errors, 0);
    Ok(())
}
