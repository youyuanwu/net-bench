use anyhow::{Result, ensure};
use bench_common::echo::client::{Group, Load, Report};
use clap::Parser;
use std::{net::Ipv4Addr, sync::mpsc};
use tokio_util::compat::FuturesAsyncReadCompatExt;
use xdp_net::tcp::TcpStream;
use xdp_net_bench::{DeviceArgs, drain, log_stats, options};

#[derive(Parser)]
#[command(about = "Native AF_XDP TCP echo client on a dedicated data interface")]
struct Args {
    #[command(flatten)]
    device: DeviceArgs,
    #[arg(long)]
    bind: Ipv4Addr,
    #[command(flatten)]
    load: Load,
    #[arg(long, value_enum, default_value = "text")]
    report: Report,
}

fn main() -> Result<()> {
    let args = Args::parse();
    let peer = args.load.connect;
    ensure!(
        peer.port() != 0
            && *peer.ip() != args.bind
            && peer.ip().octets()[..3] == args.bind.octets()[..3],
        "--connect requires a distinct peer on the data /24 and a nonzero port"
    );
    let device = &args.device;
    let app = device.client_app(args.bind)?;
    let shutdown = app.shutdown_handle();
    ctrlc::set_handler(move || shutdown.request())?;
    let group = Group::new(args.load, device.queues as usize);
    let (send, receive) = mpsc::channel();
    let stats = app.run_with_stats(|worker| {
        let send = send.clone();
        let group = &group;
        async move {
            device.prepare_worker(worker.queue_id)?;
            let queue = worker.queue_id as usize;
            let count = group.connections(queue);
            let mut streams = Vec::with_capacity(count);
            for _ in 0..count {
                let stream = TcpStream::connect(&worker.reactor, peer, options()).await?;
                streams.push(stream.compat());
            }
            eprintln!("XDP client ready: queue_id={queue} connections={count}");
            let sample = group.measure(queue, streams).await?;
            drain(&worker).await?;
            send.send(sample)?;
            Ok(())
        }
    })?;
    log_stats(&stats);
    drop(send);
    group.combine("xdp-both", receive)?.print(args.report)?;
    Ok(())
}
