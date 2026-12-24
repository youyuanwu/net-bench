use bench_common::echo::{merge_connections, stream_client_conn};
use bench_common::load::per_conn_rate;
use bench_common::{Measurement, spawn_resource_sampler};
use clap::{Parser, ValueEnum};
use dpdk_net::api::rte::eth::{EthDev, EthDevBuilder};
use dpdk_net::api::rte::pktmbuf::{MemPool, MemPoolConfig};
use dpdk_net::api::rte::queue::{RxQueue, TxQueue};
use dpdk_net::device::DpdkDevice;
use dpdk_net::runtime::{Reactor, ReactorHandle};
use dpdk_net::socket::TcpStream;
use dpdk_net_bench::{DeviceArgs, check_vf};
use serde::Serialize;
use smoltcp::iface::{Config, Interface};
use smoltcp::wire::{EthernetAddress, IpCidr};
use std::cell::Cell;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::num::{NonZeroU64, NonZeroUsize};
use std::rc::Rc;
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::task::{JoinSet, LocalSet};
use tokio_util::compat::FuturesAsyncReadCompatExt;

#[derive(Clone, Copy, ValueEnum)]
enum Report {
    Text,
    Json,
}

#[derive(Parser)]
#[command(about = "Single-queue DPDK TCP echo client for a dedicated Azure data NIC")]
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

async fn measure(handle: &ReactorHandle, load: &Load) -> dpdk_net::Result<ResultRow> {
    let connections = load.connections.get();
    let depth = load.in_flight.get();
    let mut streams = Vec::with_capacity(connections);
    for _ in 0..connections {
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
    let start = Instant::now() + Duration::from_secs(load.warmup);
    let end = start + Duration::from_secs(load.duration.get());
    let sampler = spawn_resource_sampler(start, end);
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
    Ok(ResultRow {
        mode: "echo",
        transport: "tcp",
        flavor: "dpdk-both",
        connections,
        threads: 1,
        in_flight: depth,
        measurement: Measurement::from_histogram(
            &hist,
            load.duration.get(),
            payload.len(),
            0,
            target,
            sampler.await??,
        ),
    })
}

fn reactor(
    port: &EthDev,
    pool: Arc<MemPool>,
    ip: Ipv4Addr,
    gateway: Ipv4Addr,
) -> dpdk_net::Result<Reactor<DpdkDevice>> {
    let mut device = DpdkDevice::new(
        RxQueue::new(port.port_id(), 0),
        TxQueue::new(port.port_id(), 0),
        pool,
        1500,
        2048,
    );
    let mac = EthernetAddress(port.mac_addr()?.addr_bytes);
    let mut iface = Interface::new(Config::new(mac.into()), &mut device, Instant::now().into());
    iface.update_ip_addrs(|ips| ips.push(IpCidr::new(ip.into(), 24)).unwrap());
    iface.routes_mut().add_default_ipv4_route(gateway)?;
    Ok(Reactor::new(device, iface))
}

async fn run(
    reactor: Reactor<DpdkDevice>,
    work: impl Future<Output = dpdk_net::Result<ResultRow>>,
) -> dpdk_net::Result<ResultRow> {
    tokio::select! {
        _ = reactor.run(Rc::new(Cell::new(false))) => Err("DPDK reactor stopped early".into()),
        result = work => result,
    }
}

fn main() -> dpdk_net::Result<()> {
    let args = Args::parse();
    if args.device.cores.len() != 1 {
        return Err("DPDK active opens require a single RX queue".into());
    }
    let peer = *args.load.connect.ip();
    if args.load.connect.port() == 0
        || peer == args.bind
        || peer.octets()[..3] != args.bind.octets()[..3]
    {
        return Err("--connect requires a distinct peer on the data /24 and a nonzero port".into());
    }
    // DpdkApp's busy worker has no Tokio timer driver. The shared echo client
    // needs one for pacing, measurement and drain deadlines.
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_time()
        .build()?;
    let port = args.device.init(args.bind)?;
    let pool = Arc::new(MemPool::create(
        "dpdk_client_pool",
        &MemPoolConfig::new().num_mbufs(8192).data_room_size(2176),
    )?);
    let dev = EthDevBuilder::new(port.id).build(&pool)?;
    let result = reactor(&dev, pool.clone(), args.bind, args.device.gateway)
        .and_then(|stack| {
            let handle = stack.handle();
            LocalSet::new().block_on(&runtime, run(stack, measure(&handle, &args.load)))
        })
        .and_then(|row| {
            check_vf(port.vf)?;
            Ok(row)
        });
    let stopped = dev.stop();
    let closed = dev.close();
    stopped?;
    closed?;
    let row = result?;
    match args.report {
        Report::Text => row.measurement.print_text(),
        Report::Json => println!("{}", serde_json::to_string(&row)?),
    }
    Ok(())
}

#[test]
fn ring_client_measures_pipelined_echo() -> dpdk_net::Result<()> {
    use dpdk_net::api::rte::eal::EalBuilder;
    use dpdk_net::api::rte::lcore::Lcore;
    use dpdk_net_util::WorkerContext;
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
    let pool = Arc::new(MemPool::create(
        "client_test",
        &MemPoolConfig::new().num_mbufs(1024).data_room_size(2176),
    )?);
    let dev = EthDevBuilder::new(0).build(&pool)?;
    let load = Load {
        connect: "192.0.2.4:50051".parse()?,
        connections: 2.try_into()?,
        in_flight: 4.try_into()?,
        payload: 64.try_into()?,
        warmup: 0,
        duration: 1.try_into()?,
        target_rps: None,
    };
    let stack = reactor(
        &dev,
        pool.clone(),
        *load.connect.ip(),
        Ipv4Addr::new(192, 0, 2, 1),
    )?;
    let lcore = Lcore::current().unwrap();
    let ctx = WorkerContext {
        queue_id: 0,
        lcore,
        socket_id: lcore.socket_id(),
        reactor: stack.handle(),
    };
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_time()
        .build()?;
    let handle = stack.handle();
    let work = async {
        let stop = CancellationToken::new();
        let server = dpdk_net_bench::serve(
            ctx,
            load.connect,
            Arc::new(AtomicUsize::new(1)),
            stop.clone(),
        );
        let client = async {
            let result = measure(&handle, &load).await;
            stop.cancel();
            result
        };
        let (_, row) = tokio::try_join!(biased; server, client)?;
        dpdk_net::Result::Ok(row)
    };
    let row = LocalSet::new().block_on(&runtime, run(stack, work))?;
    dev.stop()?;
    dev.close()?;
    assert!(row.measurement.total_requests > 0);
    assert_eq!(row.measurement.errors, 0);
    Ok(())
}
