use clap::Parser;
use rdma_io_bench::common::{EndpointArgs, ServerOpts};
use rdma_io_bench::{echo, grpc, h1, streams};
use std::net::SocketAddr;
use tokio::signal::unix::{SignalKind, signal};

#[derive(Parser)]
#[command(about = "TCP and native RDMA benchmark server")]
struct Args {
    #[arg(long, default_value = "0.0.0.0:50051")]
    bind: SocketAddr,
    #[command(flatten)]
    endpoint: EndpointArgs,
    /// Tokio worker threads (0 = runtime default).
    #[arg(long, default_value_t = 0)]
    threads: usize,
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args = Args::parse();
    let endpoint = args.endpoint;
    let runtime = endpoint.runtime(args.threads)?;
    let opts = ServerOpts {
        bind: args.bind,
        connections: endpoint.connections,
        payload: endpoint.payload,
        completion_mode: endpoint.completion_mode.unwrap_or_default(),
        cert: endpoint.cert,
        key: endpoint.key,
    };
    runtime.block_on(async {
        // Register before advertising readiness: abrupt teardown can wedge MANA RDMA-CM.
        let mut term = signal(SignalKind::terminate())?;
        let mut int = signal(SignalKind::interrupt())?;
        let shutdown = async move {
            tokio::select! {
                _ = term.recv() => {}
                _ = int.recv() => {}
            }
        };
        match endpoint.mode.as_str() {
            "tcp" => grpc::run_tcp_server(&opts, shutdown).await,
            "tcp1" => h1::run_tcp1_server(&opts, shutdown).await,
            "echo" => echo::run_tcp_echo_server(args.bind, shutdown).await,
            mode => {
                streams::run_stream_server(
                    &opts,
                    mode,
                    &endpoint.transport,
                    endpoint.in_flight,
                    shutdown,
                )
                .await
            }
        }
    })?;
    bench_common::lifecycle::shutdown()?;
    Ok(())
}
