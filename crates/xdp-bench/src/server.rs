use anyhow::{Result, ensure};
use bench_common::queue::{Server, ServerArgs};
use clap::Parser;
use std::net::SocketAddrV4;
use std::sync::atomic::{AtomicUsize, Ordering};
use tokio::task::JoinSet;
use tokio_util::{compat::FuturesAsyncReadCompatExt, sync::CancellationToken};
use xdp_net::{WorkerContext, tcp::TcpListener};
use xdp_net_bench::{DeviceArgs, drain, log_stats, options};

#[derive(Parser)]
#[command(about = "Native AF_XDP TCP echo or TLS gRPC server on a dedicated data interface")]
struct Args {
    #[command(flatten)]
    device: DeviceArgs,
    #[arg(long)]
    bind: SocketAddrV4,
    #[command(flatten)]
    workload: ServerArgs,
}

fn main() -> Result<()> {
    let args = Args::parse();
    ensure!(args.bind.port() != 0, "--bind requires a nonzero port");
    let server = args.workload.server()?;
    let stop = CancellationToken::new();
    let signal = stop.clone();
    ctrlc::set_handler(move || signal.cancel())?;
    let remaining = AtomicUsize::new(args.device.queues as usize);
    let stats = args
        .device
        .app(*args.bind.ip())?
        .run_with_stats(|worker| serve(worker, &args, &remaining, stop.clone(), &server))?;
    log_stats(&stats);
    bench_common::lifecycle::shutdown()?;
    Ok(())
}

async fn serve(
    worker: WorkerContext,
    args: &Args,
    remaining: &AtomicUsize,
    stop: CancellationToken,
    server: &Server,
) -> Result<()> {
    args.device.prepare_worker(worker.queue_id)?;
    let mut listener = TcpListener::bind(&worker.reactor, args.bind.port(), 8, options())?;
    let mut tasks = JoinSet::new();
    let mut connections = 0u64;
    if remaining.fetch_sub(1, Ordering::AcqRel) == 1 {
        bench_common::lifecycle::ready("xdp", args.bind)?;
    }
    loop {
        tokio::select! {
            _ = stop.cancelled() => break,
            Some(done) = tasks.join_next(), if !tasks.is_empty() => done??,
            stream = listener.accept() => {
                tasks.spawn_local(server.clone().serve(stream?.compat()));
                connections += 1;
            }
        }
    }
    drop(listener);
    while let Some(done) = tasks.join_next().await {
        done??;
    }
    drain(&worker).await?;
    eprintln!(
        "XDP server drained: queue_id={} connections={connections}",
        worker.queue_id
    );
    Ok(())
}

#[tokio::test]
async fn outstanding_replies_at_disconnect_fail_the_sample() {
    use std::io;
    use tokio::io::AsyncWriteExt;
    let (mut peer, server) = tokio::io::duplex(64);
    peer.write_all(&[0; 64]).await.unwrap();
    drop(peer);
    assert_eq!(
        Server::default().serve(server).await.unwrap_err().kind(),
        io::ErrorKind::BrokenPipe
    );
}
