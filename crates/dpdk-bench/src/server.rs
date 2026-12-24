use clap::Parser;
use dpdk_net_bench::{DeviceArgs, check_vf, serve};
use dpdk_net_util::{ArpQueue, DpdkApp, PollMode};
use std::net::SocketAddrV4;
use std::sync::Arc;
use std::sync::atomic::AtomicUsize;
use tokio_util::sync::CancellationToken;

#[derive(Parser)]
#[command(about = "DPDK TCP echo server for a dedicated Azure data NIC")]
struct Args {
    /// Private data IP and TCP port.
    #[arg(long)]
    bind: SocketAddrV4,
    #[command(flatten)]
    device: DeviceArgs,
}

fn main() -> dpdk_net::Result<()> {
    let args = Args::parse();
    if args.bind.port() == 0 {
        return Err("--bind requires a nonzero port".into());
    }
    let stop = CancellationToken::new();
    let signal = stop.clone();
    ctrlc::set_handler(move || {
        eprintln!("shutdown signal received; draining connections");
        signal.cancel();
    })?;
    let port = args.device.init(*args.bind.ip())?;
    let remaining = Arc::new(AtomicUsize::new(args.device.cores.len()));
    let vf = port.vf;
    DpdkApp::new()
        .eth_dev(port.id)
        .arp_queue(if vf.is_some() {
            ArpQueue::Last
        } else {
            ArpQueue::First
        })
        .ip(*args.bind.ip())
        .gateway(args.device.gateway)
        .poll_mode(PollMode::Busy)
        .run(move |ctx| {
            let first = ctx.queue_id == 0;
            let worker = serve(ctx, args.bind, remaining.clone(), stop.clone());
            // DpdkApp propagates a failed worker to the entire lcore group.
            async move {
                worker.await.expect("DPDK echo worker failed");
                if first {
                    check_vf(vf).expect("MANA VF counters");
                }
            }
        });
    Ok(())
}
