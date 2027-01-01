//! DPDK device setup, TCP serving and the Quinn UDP bridge.

use bench_common::queue::Server;
use dpdk_net::api::rte::eal::{Eal, EalBuilder};
use dpdk_net::api::rte::eth::{EthDev, format_mac_addr, iter_all_ports, iter_ports};
use dpdk_net::api::rte::lcore::Lcore;
use dpdk_net::socket::TcpListener;
use dpdk_net_quinn::DpdkQuinnRuntime;
use dpdk_net_util::{DeviceProfile, DpdkApp, DpdkBridge, PollMode, WorkerContext};
use nix::sched::{CpuSet, sched_getaffinity, sched_setaffinity};
use nix::unistd::Pid;
use std::ffi::CStr;
use std::fs;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::num::NonZeroU32;
use std::path::Path;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use tokio::task::JoinSet;
use tokio_util::compat::FuturesAsyncReadCompatExt;
use tokio_util::sync::CancellationToken;

#[derive(clap::Args)]
pub struct DeviceArgs {
    /// Gateway on the data NIC's /24 subnet.
    #[arg(long)]
    pub gateway: Ipv4Addr,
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
    pub cores: Vec<u16>,
    /// Run gRPC over HTTP/3 on this CPU, with one separate adaptive DPDK core.
    #[arg(long, conflicts_with = "mode", requires_all = ["cert", "idle_poll_threshold"])]
    pub quinn_core: Option<usize>,
    /// Arm RX interrupts after this many consecutive idle turns. Required for Quinn; omit for busy-poll TCP.
    #[arg(long)]
    pub idle_poll_threshold: Option<NonZeroU32>,
}

impl DeviceArgs {
    fn device(&self, ip: Ipv4Addr) -> dpdk_net::Result<String> {
        if self.vmbus.is_some() && !self.cores.len().is_power_of_two() {
            return Err("NetVSC/MANA requires a power-of-two queue count".into());
        }
        if ip.is_unspecified() {
            return Err("--bind requires a specific IPv4 address".into());
        }
        if ip.octets()[..3] != self.gateway.octets()[..3] || ip == self.gateway {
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

    pub fn init(&self, ip: Ipv4Addr) -> dpdk_net::Result<Port> {
        if let Some(core) = self.quinn_core {
            let [poll] = self.cores.as_slice() else {
                return Err("DPDK Quinn requires exactly one polling core".into());
            };
            let allowed = sched_getaffinity(Pid::from_raw(0))?;
            if core == usize::from(*poll)
                || !allowed.is_set(core)?
                || !allowed.is_set((*poll).into())?
            {
                return Err("DPDK Quinn requires two distinct available CPUs".into());
            }
        }
        tracing_subscriber::fmt()
            .with_ansi(false)
            .with_writer(std::io::stderr)
            .with_env_filter(tracing_subscriber::EnvFilter::from_default_env())
            .init();
        let cores = self
            .cores
            .iter()
            .map(u16::to_string)
            .collect::<Vec<_>>()
            .join(",");
        let mut builder = EalBuilder::new()
            .in_memory()
            .arg("--no-telemetry")
            .file_prefix("net_bench_dpdk")
            .allow(self.device(ip)?)
            .core_list(cores);
        if let Some(guid) = &self.vmbus {
            builder = builder.allow(format!("vmbus:{guid}"));
        }
        let eal = builder.init()?;
        if Lcore::count() as usize != self.cores.len() {
            return Err("expected one DPDK worker per requested CPU".into());
        }
        let (device, vf) = if self.vmbus.is_some() {
            let (port, vf) = netvsc_port(&self.mac)?;
            // SAFETY: NetVSC starts the MAC-matched VF with the same RX queue
            // IDs and interrupt settings. The exclusive handoff spans app.run.
            let device = unsafe { DeviceProfile::new(port).with_rx_interrupt_source(vf) };
            (device.with_validator(validate_mana_interrupts), Some(vf))
        } else {
            let mut port = None;
            for id in iter_ports() {
                if format_mac_addr(&EthDev::new(id).mac_addr()?) != self.mac {
                    continue;
                }
                if port.is_some() {
                    return Err("multiple DPDK ports match the data MAC".into());
                }
                port = Some(id);
            }
            let id = port.ok_or("no DPDK port matches the data MAC")?;
            (DeviceProfile::new(id), None)
        };
        if self.cores.len() > 1 && EthDev::new(device.port_id()).info()?.reta_size == 0 {
            return Err("multiple queues require RSS support".into());
        }
        let mut app = DpdkApp::new().eth_dev(device).ip(ip).gateway(self.gateway);
        if let Some(idle_poll_threshold) = self.idle_poll_threshold {
            app = app.poll_mode(PollMode::Adaptive {
                idle_poll_threshold,
            });
            tracing::info!(%idle_poll_threshold, "Adaptive RX polling");
        }
        Ok(Port { app, vf, _eal: eal })
    }
}

pub struct Port {
    pub app: DpdkApp,
    pub vf: Option<u16>,
    _eal: Eal,
}

pub fn run_quinn<T: Send, F: Future<Output = dpdk_net::Result<T>>>(
    app: DpdkApp,
    vf: Option<u16>,
    core: usize,
    run: impl FnOnce(DpdkQuinnRuntime) -> F + Send,
) -> dpdk_net::Result<T> {
    let (start, ready) =
        std::sync::mpsc::channel::<(DpdkBridge, tokio::sync::oneshot::Sender<()>)>();
    std::thread::scope(|scope| {
        let task = scope.spawn(move || {
            let (bridge, mut done) = ready.recv()?;
            // EAL pins the calling thread. Restore only the assigned application CPU.
            let mut mask = CpuSet::new();
            mask.set(core)?;
            sched_setaffinity(Pid::from_raw(0), &mask)?;
            let result = tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()?
                .block_on(async {
                    tokio::select! {
                        result = run(DpdkQuinnRuntime::new(bridge)) => result,
                        _ = done.closed() => Err("DPDK queue stopped before Quinn".into()),
                    }
                })?;
            done.send(())
                .map_err(|_| "DPDK queue stopped before Quinn")?;
            Ok(result)
        });
        app.run(move |ctx| {
            let start = start.clone();
            async move {
                let (bridge, workers) = DpdkBridge::pair();
                workers.spawn(&ctx.reactor);
                let (done, finished) = tokio::sync::oneshot::channel();
                start
                    .send((bridge, done))
                    .expect("Quinn thread exited before startup");
                // Preserve the original application error if setup failed before any traffic.
                if finished.await.is_ok() {
                    check_vf(vf).expect("MANA VF counters");
                }
            }
        });
        task.join().expect("Quinn thread panicked")
    })
}

pub fn check_vf(vf: Option<u16>) -> dpdk_net::Result<()> {
    if let Some(vf) = vf {
        let stats = EthDev::new(vf).stats()?;
        eprintln!(
            "MANA VF packets: rx={} tx={}",
            stats.ipackets, stats.opackets
        );
        if stats.ipackets == 0 || stats.opackets == 0 {
            return Err("no bidirectional MANA VF traffic".into());
        }
    }
    Ok(())
}

fn validate_mana_interrupts(data: &EthDev, source: &EthDev) -> dpdk_net::Result<()> {
    let port_id = data.port_id();
    let interrupt_port = source.port_id();
    if netvsc_port(&format_mac_addr(&data.mac_addr()?))? != (port_id, interrupt_port) {
        return Err("NetVSC/MANA interrupt pairing changed during startup".into());
    }
    tracing::info!(port_id, interrupt_port, "Using MANA VF RX interrupts");
    Ok(())
}

fn netvsc_port(mac: &str) -> dpdk_net::Result<(u16, u16)> {
    // NetVSC owns the VF, so the normal ownerless-port iterator omits it.
    let mut netvsc = None;
    let mut mana = None;
    for id in iter_all_ports() {
        let dev = EthDev::new(id);
        if format_mac_addr(&dev.mac_addr()?) != mac {
            return Err("unexpected MAC on the NetVSC/MANA port pair".into());
        }
        let driver = dev.info()?.driver_name;
        if driver.is_null() {
            return Err("DPDK port has no driver name".into());
        }
        // SAFETY: DPDK owns the nul-terminated PMD name for the probed port.
        let slot = match unsafe { CStr::from_ptr(driver) }.to_bytes() {
            b"net_netvsc" => &mut netvsc,
            b"net_mana" => &mut mana,
            name => {
                return Err(
                    format!("unexpected DPDK driver: {}", String::from_utf8_lossy(name)).into(),
                );
            }
        };
        if slot.replace(id).is_some() {
            return Err("ambiguous NetVSC/MANA port pair".into());
        }
    }
    Ok((
        netvsc.ok_or("missing NetVSC port")?,
        mana.ok_or("missing MANA VF")?,
    ))
}

pub async fn serve(
    ctx: WorkerContext,
    bind: SocketAddrV4,
    remaining: Arc<AtomicUsize>,
    stop: CancellationToken,
    server: Server,
) -> dpdk_net::Result<()> {
    let mut listener = TcpListener::bind_with_backlog(&ctx.reactor, bind.port(), 65536, 65536, 8)?;
    if remaining.fetch_sub(1, Ordering::AcqRel) == 1 {
        bench_common::lifecycle::ready("dpdk", bind)?;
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
                let stream = stream.compat();
                let server = server.clone();
                let conn_id = connections;
                connections += 1;
                tracing::debug!(target: "dpdk_bench_server", queue_id, lcore, conn_id, "DPDK connection accepted");
                tasks.spawn_local(async move {
                    let result = server.serve(stream).await;
                    tracing::debug!(target: "dpdk_bench_server", queue_id, lcore, conn_id, ?result, "DPDK connection closed");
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
    use dpdk_net_util::DpdkApp;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};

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
            let server = serve(
                ctx,
                bind,
                Arc::new(AtomicUsize::new(1)),
                stop.clone(),
                Server::default(),
            );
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
