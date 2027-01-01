use bench_common::queue::{Group, Load, Sample};
use clap::Parser;
use dpdk_net::api::Errno;
use dpdk_net::api::rte::eth::{EthDev, RSS_KEY_40, rss_hf};
use dpdk_net::runtime::{ReactorHandle, RssProfile, RssSnapshot};
use dpdk_net::socket::TcpStream;
use dpdk_net_bench::{DeviceArgs, check_vf, run_quinn};
use dpdk_net_quinn::DpdkQuinnRuntime;
use dpdk_net_util::ArpQueue;
use std::ffi::CStr;
use std::net::Ipv4Addr;
use std::sync::{Arc, mpsc};
use std::time::Duration;
use tokio_util::compat::FuturesAsyncReadCompatExt;

#[derive(Parser)]
#[command(about = "DPDK TCP echo or TLS gRPC (HTTP/2 or Quinn HTTP/3) client")]
struct Args {
    #[command(flatten)]
    device: DeviceArgs,
    /// Local private data address.
    #[arg(long)]
    bind: Ipv4Addr,
    #[command(flatten)]
    load: Load,
}

async fn measure_quinn(
    runtime: DpdkQuinnRuntime,
    load: &Load,
) -> dpdk_net::Result<bench_common::Measurement> {
    // The bridge binds a concrete port, not a kernel-assigned ephemeral port.
    let mut endpoint = runtime
        .endpoint(quinn::EndpointConfig::default(), None, 50052)
        .await?;
    let uri: http::Uri = format!("https://{}", load.connect).parse()?;
    let connector = h3_common::quinn_connector(&mut endpoint, uri.clone(), &load.cert)?;
    let clients = h3_common::connect(uri, connector, load.connections.get()).await?;
    let result = bench_common::grpc::measure(
        clients,
        load.payload.get(),
        load.in_flight.get(),
        load.warmup,
        load.duration.get(),
        load.client.target_rps.map(|rate| rate.get()),
        true,
    )
    .await;
    endpoint.close(0u32.into(), b"client done");
    endpoint.wait_idle().await;
    Ok(result?)
}

async fn measure(handle: &ReactorHandle, group: &Group, queue: u16) -> dpdk_net::Result<Sample> {
    let load = &group.load;
    let count = group.connections(queue.into());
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
    eprintln!("DPDK client ready: queue_id={queue} connections={count}");
    Ok(group.measure(queue.into(), streams).await?)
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
    args.load.validate_peer(args.bind)?;
    if let Some(core) = args.device.quinn_core {
        let load = &args.load;
        load.client.validate_workload(false)?;
        let port = args.device.init(args.bind)?;
        let measurement = run_quinn(port.app, port.vf, core, |runtime| {
            measure_quinn(runtime, load)
        })?;
        let mut result = bench_common::BenchResult::<()>::new(
            "dpdk",
            "h3",
            "quinn",
            load.connections.get(),
            2,
            load.in_flight.get(),
            measurement,
        );
        result.flavor = Some("h3-quinn-dpdk");
        result.threading = Some("bridge");
        result.idle_poll_threshold = args.device.idle_poll_threshold;
        result.print(load.client.report)?;
        return Ok(());
    }
    let port = args.device.init(args.bind)?;
    let vf = port.vf;
    let mut app = port.app.enable_time();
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
                .expect("DPDK client failed");
            if ctx.queue_id == 0 {
                check_vf(vf).expect("MANA VF counters");
            }
            send.send(sample).expect("client collector dropped");
        }
    });
    let mut result = group.combine("dpdk", receive)?;
    if let Some(threshold) = args.device.idle_poll_threshold {
        result.flavor = Some("dpdk-adaptive");
        result.idle_poll_threshold = Some(threshold);
    }
    result.print(group.load.client.report)?;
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
fn ring_client_measures_pipelined_echo_and_grpc() -> dpdk_net::Result<()> {
    use bench_common::queue::{Mode, ServerArgs};
    use dpdk_net::api::rte::eal::EalBuilder;

    let dir = tempfile::tempdir()?;
    let cert = dir.path().join("cert.pem");
    let key = dir.path().join("key.pem");
    let output = std::process::Command::new("openssl")
        .current_dir(dir.path())
        .args([
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            "key.pem",
            "-out",
            "cert.pem",
            "-days",
            "1",
            "-subj",
            "/CN=rdma-bench",
            "-addext",
            "subjectAltName=DNS:rdma-bench",
            "-addext",
            "basicConstraints=critical,CA:FALSE",
        ])
        .output()?;
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let allowed = nix::sched::sched_getaffinity(nix::unistd::Pid::from_raw(0))?;
    let mut cpus = (0..nix::sched::CpuSet::count()).filter(|&cpu| allowed.is_set(cpu).unwrap());
    let cpu = cpus.next().ok_or("no CPU available")?;
    let quinn_core = cpus.next().unwrap_or(cpu);
    let _eal = EalBuilder::new()
        .no_huge()
        .no_pci()
        .arg("--no-shconf")
        .arg("--no-telemetry")
        .arg(format!("--lcores=0@{cpu}"))
        .vdev("net_ring0")
        .vdev("net_ring1")
        .vdev("net_ring2")
        .init()?;
    let grpc = ServerArgs::try_parse_from([
        "server",
        "--mode",
        "tcp",
        "--cert",
        cert.to_str().unwrap(),
        "--key",
        key.to_str().unwrap(),
    ])?
    .server()?;
    ring_sample(0, Mode::Echo, Default::default(), Default::default())?;
    ring_sample(1, Mode::Grpc, cert.clone(), grpc)?;

    let ip = Ipv4Addr::new(192, 0, 2, 4);
    let app = dpdk_net_util::DpdkApp::new()
        .eth_dev(2)
        .ip(ip)
        .gateway(Ipv4Addr::new(192, 0, 2, 1))
        .mbufs_per_queue(1024)
        .descriptors(128, 128);
    run_quinn(app, None, quinn_core, |runtime| async move {
        let mask = nix::sched::sched_getaffinity(nix::unistd::Pid::from_raw(0))?;
        assert!(mask.is_set(quinn_core)?);
        assert_eq!(mask.is_set(cpu)?, cpu == quinn_core);
        let config = h3_common::quinn_server(&cert, &key, 4)?;
        let server = runtime
            .endpoint(quinn::EndpointConfig::default(), Some(config), 50051)
            .await?;
        let mut client = runtime
            .endpoint(quinn::EndpointConfig::default(), None, 50052)
            .await?;
        let uri: http::Uri = format!("https://{ip}:50051").parse()?;
        let connector = h3_common::quinn_connector(&mut client, uri.clone(), &cert)?;
        tokio::select! {
            result = h3_common::serve_quinn(server, "dpdk") => {
                result?;
                Err("Quinn server exited before the probes completed".into())
            }
            result = h3_common::connect(uri, connector, 2) => {
                assert_eq!(result?.len(), 2);
                Ok(())
            }
        }
    })
}

#[cfg(test)]
fn ring_sample(
    port: u16,
    mode: bench_common::queue::Mode,
    cert: std::path::PathBuf,
    server: bench_common::queue::Server,
) -> dpdk_net::Result<()> {
    use dpdk_net_util::DpdkApp;
    use std::sync::atomic::AtomicUsize;
    use tokio_util::sync::CancellationToken;

    let paced = mode == bench_common::queue::Mode::Grpc;
    let load = Load {
        mode,
        cert,
        connect: "192.0.2.4:50051".parse()?,
        connections: 2.try_into()?,
        in_flight: 4.try_into()?,
        payload: 64.try_into()?,
        warmup: 0,
        duration: 1.try_into()?,
        client: bench_common::ClientArgs {
            target_rps: paced.then_some(20.try_into()?),
            echo_diagnostics: !paced,
            ..Default::default()
        },
    };
    let group = Arc::new(Group::new(load, 1));
    let shared = group.clone();
    let (send, receive) = mpsc::channel();
    DpdkApp::new()
        .eth_dev(port)
        .ip(*group.load.connect.ip())
        .gateway(Ipv4Addr::new(192, 0, 2, 1))
        .mbufs_per_queue(1024)
        .descriptors(128, 128)
        .enable_time()
        .run(move |ctx| {
            let handle = ctx.reactor.clone();
            let group = shared.clone();
            let send = send.clone();
            let server = server.clone();
            async move {
                let stop = CancellationToken::new();
                let server = dpdk_net_bench::serve(
                    ctx,
                    group.load.connect,
                    Arc::new(AtomicUsize::new(1)),
                    stop.clone(),
                    server,
                );
                let client = async {
                    let result = measure(&handle, &group, 0).await;
                    stop.cancel();
                    result
                };
                let (_, sample) = tokio::time::timeout(Duration::from_secs(10), async {
                    tokio::try_join!(biased; server, client)
                })
                .await
                .unwrap()
                .unwrap();
                send.send(sample).unwrap();
            }
        });
    let row = group.combine("dpdk", receive)?;
    assert!(row.measurement.total_requests > 0);
    if paced {
        assert_eq!(row.measurement.target_rps, Some(20.0));
        assert_eq!(row.measurement.total_requests, 20);
        assert!(row.measurement.echo_diagnostics.is_none());
    } else {
        let diagnostics = row.measurement.echo_diagnostics.as_ref().unwrap();
        assert_eq!(diagnostics.connections.len(), 2);
        assert!(
            diagnostics
                .connections
                .iter()
                .all(|c| c.peak_outstanding == 4)
        );
    }
    assert_eq!(row.measurement.errors, 0);
    Ok(())
}
