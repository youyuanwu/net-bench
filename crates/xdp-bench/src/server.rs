use anyhow::{Result, ensure};
use bench_common::echo::stream_echo_conn;
use clap::{Parser, ValueEnum};
use std::{io, net::SocketAddrV4};
use tokio::{
    io::{AsyncRead, AsyncWrite, AsyncWriteExt},
    task::JoinSet,
};
use tokio_util::{compat::FuturesAsyncReadCompatExt, sync::CancellationToken};
use xdp_net::{WorkerContext, tcp::TcpListener};
use xdp_net_bench::{app, drain, log_stats, options};

#[derive(Clone, Copy, ValueEnum)]
enum Client {
    Kernel,
    Xdp,
}

#[derive(Parser)]
#[command(about = "Native AF_XDP TCP echo server on a dedicated data interface")]
struct Args {
    #[arg(long)]
    interface: String,
    #[arg(long)]
    bind: SocketAddrV4,
    #[arg(long, value_enum)]
    client: Client,
}

fn main() -> Result<()> {
    let args = Args::parse();
    ensure!(args.bind.port() != 0, "--bind requires a nonzero port");
    let stop = CancellationToken::new();
    let signal = stop.clone();
    ctrlc::set_handler(move || {
        eprintln!("shutdown signal received; draining connections");
        signal.cancel();
    })?;
    let stats = app(args.interface, *args.bind.ip())?
        .run_with_stats(|worker| serve(worker, args.bind, args.client, stop.clone()))?;
    log_stats(&stats);
    Ok(())
}

async fn serve(
    worker: WorkerContext,
    bind: SocketAddrV4,
    client: Client,
    stop: CancellationToken,
) -> Result<()> {
    let mut listener = TcpListener::bind(&worker.reactor, bind.port(), 8, options())?;
    let mut tasks = JoinSet::new();
    eprintln!("XDP server listening on {bind} (mode=echo, transport=tcp)");
    loop {
        tokio::select! {
            _ = stop.cancelled() => break,
            Some(done) = tasks.join_next(), if !tasks.is_empty() => done??,
            stream = listener.accept() => {
                tasks.spawn_local(echo(stream?.compat(), client));
            }
        }
    }
    drop(listener);
    while let Some(done) = tasks.join_next().await {
        done??;
    }
    drain(&worker).await
}

async fn echo(mut stream: impl AsyncRead + AsyncWrite + Unpin, client: Client) -> io::Result<()> {
    let result = match stream_echo_conn(&mut stream).await {
        Ok(()) => stream.shutdown().await,
        Err(e) => Err(e),
    };
    // The kernel client stops reading at cutoff, so even the final
    // ACK-waiting flush can see a reset. The XDP client drains.
    result.or_else(|e| match (client, e.kind()) {
        (
            Client::Kernel,
            io::ErrorKind::NotConnected
            | io::ErrorKind::ConnectionReset
            | io::ErrorKind::BrokenPipe,
        ) => {
            eprintln!("XDP echo kernel peer disconnected: {e}");
            Ok(())
        }
        _ => Err(e),
    })
}

#[tokio::test]
async fn only_kernel_peers_can_leave_replies_outstanding_at_cutoff() {
    for client in [Client::Kernel, Client::Xdp] {
        let (mut peer, server) = tokio::io::duplex(64);
        peer.write_all(&[0; 64]).await.unwrap();
        drop(peer);
        let result = echo(server, client).await;
        match client {
            Client::Kernel => result.unwrap(),
            Client::Xdp => assert_eq!(result.unwrap_err().kind(), io::ErrorKind::BrokenPipe),
        }
    }
}
