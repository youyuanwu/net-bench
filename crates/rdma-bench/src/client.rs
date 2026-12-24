use bench_common::ClientArgs;
use clap::Parser;
use rdma_io_bench::common::{ClientOpts, EndpointArgs};
use rdma_io_bench::{echo, grpc, h1, streams};
use std::net::SocketAddr;
use std::num::NonZeroU64;

#[derive(Parser)]
#[command(about = "TCP and native RDMA benchmark client")]
struct Args {
    #[arg(long, default_value = "127.0.0.1:50051")]
    connect: SocketAddr,
    #[command(flatten)]
    endpoint: EndpointArgs,
    /// Tokio worker threads (0 = runtime default).
    #[arg(long, default_value_t = 2)]
    threads: usize,
    /// Connection retries for the raw TCP echo baseline.
    #[arg(long, default_value_t = 5)]
    connect_retries: u32,
    #[arg(long, default_value_t = 10, value_parser = clap::value_parser!(u64).range(1..))]
    duration: u64,
    #[arg(long, default_value_t = 5)]
    warmup: u64,
    #[command(flatten)]
    client: ClientArgs,
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args = Args::parse();
    let endpoint = args.endpoint;
    if args.client.target_rps.is_some() && matches!(endpoint.mode.as_str(), "rh2" | "tcp") {
        return Err("--target-rps is only supported for echo and HTTP/1.1".into());
    }
    let runtime = endpoint.runtime(args.threads)?;
    let opts = ClientOpts {
        completion_mode: endpoint.completion_mode.unwrap_or_default(),
        connect: args.connect,
        connections: endpoint.connections,
        threads: args.threads,
        in_flight: endpoint.in_flight,
        warmup: args.warmup,
        duration: args.duration,
        payload: endpoint.payload,
        target_rps: args.client.target_rps.map(NonZeroU64::get),
        cert: endpoint.cert,
        key: endpoint.key,
        report: args.client.report,
    };
    runtime.block_on(async {
        match endpoint.mode.as_str() {
            "tcp" => grpc::run_tcp_client(&opts).await,
            "tcp1" => h1::run_tcp1_client(&opts).await,
            "echo" => echo::run_tcp_echo_client(&opts, args.connect_retries).await,
            mode => streams::run_stream_client(&opts, mode, &endpoint.transport).await,
        }
    })
}
