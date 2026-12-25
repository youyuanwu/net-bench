use clap::Parser;
use dpdk_net_bench::{DeviceArgs, check_vf, serve};
use dpdk_net_util::ArpQueue;
use std::net::SocketAddrV4;
use std::sync::Arc;
use std::sync::atomic::AtomicUsize;
use tokio_util::sync::CancellationToken;

#[derive(Parser)]
#[command(about = "DPDK TCP echo or TLS gRPC server for a dedicated Azure data NIC")]
struct Args {
    /// Private data IP and TCP port.
    #[arg(long)]
    bind: SocketAddrV4,
    #[command(flatten)]
    device: DeviceArgs,
    #[command(flatten)]
    workload: bench_common::queue::ServerArgs,
}

fn main() -> dpdk_net::Result<()> {
    let args = Args::parse();
    if args.bind.port() == 0 {
        return Err("--bind requires a nonzero port".into());
    }
    let server = args.workload.server()?;
    let stop = CancellationToken::new();
    let signal = stop.clone();
    ctrlc::set_handler(move || signal.cancel())?;
    let port = args.device.init(*args.bind.ip())?;
    let remaining = Arc::new(AtomicUsize::new(args.device.cores.len()));
    let vf = port.vf;
    port.app
        .arp_queue(if vf.is_some() {
            ArpQueue::Last
        } else {
            ArpQueue::First
        })
        .run(move |ctx| {
            let first = ctx.queue_id == 0;
            let worker = serve(
                ctx,
                args.bind,
                remaining.clone(),
                stop.clone(),
                server.clone(),
            );
            // DpdkApp propagates a failed worker to the entire lcore group.
            async move {
                worker.await.expect("DPDK worker failed");
                if first {
                    check_vf(vf).expect("MANA VF counters");
                }
            }
        });
    bench_common::lifecycle::shutdown()?;
    Ok(())
}
