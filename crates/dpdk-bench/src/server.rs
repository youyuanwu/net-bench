use bench_common::echo::stream_echo_conn;
use clap::{Parser, ValueEnum};
use dpdk_net::api::rte::eal::EalBuilder;
use dpdk_net::api::rte::eth::{EthDev, format_mac_addr, iter_ports};
use dpdk_net::api::rte::lcore::Lcore;
use dpdk_net::socket::TcpListener;
use dpdk_net_util::{ArpQueue, DpdkApp, PollMode, WorkerContext};
use std::ffi::CStr;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::num::NonZeroU32;
use std::path::Path;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::{fs, io};
use tokio::io::AsyncWriteExt;
use tokio::task::JoinSet;
use tokio_util::compat::FuturesAsyncReadCompatExt;
use tokio_util::sync::CancellationToken;

#[derive(Clone, Copy, ValueEnum)]
enum Poll {
    Busy,
    Interrupt,
    Adaptive,
}

#[derive(Parser)]
#[command(about = "DPDK TCP echo server for a dedicated Azure data NIC")]
struct Args {
    /// Private data IP and TCP port.
    #[arg(long)]
    bind: SocketAddrV4,
    /// Gateway on the data NIC's /24 subnet.
    #[arg(long)]
    gateway: Ipv4Addr,
    /// Accelerated data VF, in domain:bus:device.function form.
    #[arg(long)]
    pci: String,
    /// Data NIC MAC from the verified inventory.
    #[arg(long)]
    mac: String,
    /// Dedicated Hyper-V channel handed off by the MANA supervisor.
    #[arg(long)]
    vmbus: Option<String>,
    /// Comma-separated CPU IDs, one per RX/TX queue.
    #[arg(long, value_delimiter = ',', required = true)]
    cores: Vec<u16>,
    #[arg(long, value_enum, default_value = "busy")]
    poll_mode: Poll,
    #[arg(long, default_value_if("poll_mode", "adaptive", "64"))]
    idle_poll_threshold: Option<NonZeroU32>,
}

impl Args {
    fn polling(&self) -> dpdk_net::Result<PollMode> {
        Ok(match (self.poll_mode, self.idle_poll_threshold) {
            (Poll::Busy, None) => PollMode::Busy,
            (Poll::Interrupt, None) => PollMode::Interrupt,
            (Poll::Adaptive, Some(idle_poll_threshold)) => PollMode::Adaptive {
                idle_poll_threshold,
            },
            _ => return Err("--idle-poll-threshold requires --poll-mode adaptive".into()),
        })
    }

    fn device(&self) -> dpdk_net::Result<String> {
        if self.bind.port() == 0 || self.bind.ip().is_unspecified() {
            return Err("--bind requires a specific IPv4 address and nonzero port".into());
        }
        if self.bind.ip().octets()[..3] != self.gateway.octets()[..3]
            || self.bind.ip() == &self.gateway
        {
            return Err("--gateway must be a different address on the data /24".into());
        }
        if self.pci.len() != 12
            || !self.pci.bytes().enumerate().all(|(i, b)| match i {
                4 | 7 => b == b':',
                10 => b == b'.',
                11 => matches!(b, b'0'..=b'7'),
                _ => b.is_ascii_hexdigit(),
            })
        {
            return Err("expected a single PCI device address".into());
        }
        let device = Path::new("/sys/bus/pci/devices").join(&self.pci);
        let driver = device.join("driver").canonicalize()?;
        let mut matches = 0;
        for entry in fs::read_dir(device.join("net"))? {
            let interface = entry?.path();
            if fs::read_to_string(interface.join("address"))?.trim() == self.mac {
                for index in 0..self.cores.len() {
                    for direction in ["rx", "tx"] {
                        if !interface
                            .join(format!("queues/{direction}-{index}"))
                            .is_dir()
                        {
                            return Err(format!(
                                "missing {direction} queue {index} on {}",
                                self.pci
                            )
                            .into());
                        }
                    }
                }
                matches += 1;
            }
        }
        if matches != 1 {
            return Err("expected exactly one VF interface matching --pci and --mac".into());
        }
        // MANA can expose multiple NICs on a single PCI function. Restrict
        // probing to the data MAC rather than starting the first port.
        match driver.file_name().and_then(|s| s.to_str()) {
            Some("mana") if self.vmbus.is_some() => Ok(format!("{},mac={}", self.pci, self.mac)),
            Some("mana") => Err("use the DPDK supervisor for the MANA VMBus handoff".into()),
            Some("mlx5_core") if self.vmbus.is_none() => Ok(self.pci.clone()),
            _ => Err(format!("unsupported VF driver: {}", driver.display()).into()),
        }
    }
}

fn netvsc_port(mac: &str) -> dpdk_net::Result<(u16, u16)> {
    // The allowlist admits one VF and one synthetic port. NetVSC owns the VF,
    // so count_avail() may exclude it and the unowned port ID need not be 0.
    let mut netvsc = None;
    let mut mana = None;
    for id in [0, 1] {
        let dev = EthDev::new(id);
        if format_mac_addr(&dev.mac_addr()?) != mac {
            return Err("unexpected MAC on the NetVSC/MANA port pair".into());
        }
        let driver = dev.info()?.driver_name;
        if driver.is_null() {
            return Err("DPDK port has no driver name".into());
        }
        // SAFETY: DPDK owns the nul-terminated PMD name for the probed port.
        match unsafe { CStr::from_ptr(driver) }.to_bytes() {
            b"net_netvsc" => netvsc = Some(id),
            b"net_mana" => mana = Some(id),
            name => {
                return Err(
                    format!("unexpected DPDK driver: {}", String::from_utf8_lossy(name)).into(),
                );
            }
        }
    }
    Ok((
        netvsc.ok_or("missing NetVSC port")?,
        mana.ok_or("missing MANA VF")?,
    ))
}

async fn serve(
    ctx: WorkerContext,
    bind: SocketAddrV4,
    remaining: Arc<AtomicUsize>,
    stop: CancellationToken,
) -> dpdk_net::Result<()> {
    let mut listener = TcpListener::bind_with_backlog(&ctx.reactor, bind.port(), 65536, 65536, 8)?;
    if remaining.fetch_sub(1, Ordering::AcqRel) == 1 {
        eprintln!("DPDK server listening on {bind} (mode=echo, transport=tcp)");
    }
    let mut tasks = JoinSet::new();
    let queue_id = ctx.queue_id;
    let lcore = ctx.lcore.id();
    let mut connections = 0u64;
    loop {
        tokio::select! {
            _ = stop.cancelled() => break,
            Some(done) = tasks.join_next(), if !tasks.is_empty() => done??,
            accepted = listener.accept() => {
                let stream = accepted?;
                stream.set_nodelay(true)?;
                let mut stream = stream.compat();
                let conn_id = connections;
                connections += 1;
                tracing::debug!(queue_id, lcore, conn_id, "DPDK echo connection accepted");
                tasks.spawn_local(async move {
                    let result = match stream_echo_conn(&mut stream).await {
                        Ok(()) => stream.shutdown().await,
                        // The kernel client can close with outstanding replies at the cutoff.
                        Err(error) if matches!(error.kind(), io::ErrorKind::NotConnected
                            | io::ErrorKind::ConnectionReset | io::ErrorKind::BrokenPipe) => {
                            eprintln!("DPDK echo peer disconnected: queue_id={queue_id} conn_id={conn_id}: {error}");
                            Ok(())
                        }
                        Err(error) => Err(error),
                    };
                    tracing::debug!(queue_id, lcore, conn_id, ?result, "DPDK echo connection closed");
                    result
                });
            }
        }
    }
    drop(listener);
    while let Some(done) = tasks.join_next().await {
        done??;
    }
    eprintln!("DPDK worker drained: queue_id={queue_id} lcore={lcore} connections={connections}");
    Ok(())
}

#[test]
fn ring_echo_drains_a_pipelined_connection() -> dpdk_net::Result<()> {
    use dpdk_net::socket::TcpStream;
    use tokio::io::AsyncReadExt;

    let status = fs::read_to_string("/proc/thread-self/status")?;
    let first_cpu = status
        .lines()
        .find_map(|line| line.strip_prefix("Cpus_allowed_list:"))
        .and_then(|list| list.trim().split([',', '-']).next())
        .ok_or("no CPU available for DPDK")?;
    let _eal = EalBuilder::new()
        .no_huge()
        .no_pci()
        .arg("--no-shconf")
        .arg("--no-telemetry")
        .arg(format!("--lcores=0@{first_cpu}"))
        .vdev("net_ring0")
        .init()?;
    let bind = SocketAddrV4::new(Ipv4Addr::new(192, 0, 2, 4), 50051);
    DpdkApp::new()
        .ip(*bind.ip())
        .gateway(Ipv4Addr::new(192, 0, 2, 1))
        .mbufs_per_queue(1024)
        .descriptors(128, 128)
        .run(move |ctx| async move {
            let reactor = ctx.reactor.clone();
            let stop = CancellationToken::new();
            let server = serve(ctx, bind, Arc::new(AtomicUsize::new(1)), stop.clone());
            let client = async {
                let socket =
                    TcpStream::connect(&reactor, (*bind.ip()).into(), bind.port(), 0, 4096, 4096)?;
                socket
                    .wait_connected()
                    .await
                    .map_err(|()| "ring TCP connect failed")?;
                let mut stream = socket.compat();
                stream.write_all(&[11; 64]).await?;
                stream.write_all(&[23; 8192]).await?;
                let mut reply = [0; 8256];
                stream.read_exact(&mut reply).await?;
                assert_eq!(reply[..64], [11; 64]);
                assert_eq!(reply[64..], [23; 8192]);
                stop.cancel();
                stream.shutdown().await?;
                dpdk_net::Result::Ok(())
            };
            tokio::try_join!(biased; server, client).unwrap();
        });
    Ok(())
}

fn main() -> dpdk_net::Result<()> {
    tracing_subscriber::fmt()
        .with_ansi(false)
        .with_writer(std::io::stderr)
        .with_env_filter(tracing_subscriber::EnvFilter::from_default_env())
        .init();
    let args = Args::parse();
    let polling = args.polling()?;
    let device = args.device()?;
    let cores = args
        .cores
        .iter()
        .map(u16::to_string)
        .collect::<Vec<_>>()
        .join(",");
    let stop = CancellationToken::new();
    let signal = stop.clone();
    ctrlc::set_handler(move || {
        eprintln!("shutdown signal received; draining connections");
        signal.cancel();
    })?;
    let mut builder = EalBuilder::new()
        .in_memory()
        .arg("--no-telemetry")
        .file_prefix("net_bench_dpdk")
        .allow(device)
        .core_list(cores);
    if let Some(guid) = &args.vmbus {
        builder = builder.allow(format!("vmbus:{guid}"));
    }
    let _eal = builder.init()?;
    let queues = args.cores.len();
    if Lcore::count() as usize != queues {
        return Err("expected one DPDK worker per requested CPU".into());
    }
    let (port, vf) = if args.vmbus.is_some() {
        let (port, vf) = netvsc_port(&args.mac)?;
        (port, Some(vf))
    } else {
        let mut port = None;
        for id in iter_ports() {
            if format_mac_addr(&EthDev::new(id).mac_addr()?) != args.mac {
                continue;
            }
            if port.is_some() {
                return Err("multiple DPDK ports match the data MAC".into());
            }
            port = Some(id);
        }
        (port.ok_or("no DPDK port matches the data MAC")?, None)
    };
    if queues > 1 && EthDev::new(port).info()?.reta_size == 0 {
        return Err("multiple queues require RSS support".into());
    }
    let remaining = Arc::new(AtomicUsize::new(queues));
    DpdkApp::new()
        .eth_dev(port)
        .arp_queue(if vf.is_some() {
            ArpQueue::Last
        } else {
            ArpQueue::First
        })
        .ip(*args.bind.ip())
        .gateway(args.gateway)
        .poll_mode(polling)
        .run(move |ctx| {
            let first = ctx.queue_id == 0;
            let worker = serve(ctx, args.bind, remaining.clone(), stop.clone());
            // DpdkApp propagates a failed worker to the entire lcore group.
            async move {
                worker.await.expect("DPDK echo worker failed");
                if first && let Some(vf) = vf {
                    let stats = EthDev::new(vf).stats().expect("MANA VF counters");
                    eprintln!(
                        "MANA VF packets: rx={} tx={}",
                        stats.ipackets, stats.opackets
                    );
                    assert!(
                        stats.ipackets > 0 && stats.opackets > 0,
                        "no bidirectional MANA VF traffic"
                    );
                }
            }
        });
    Ok(())
}
