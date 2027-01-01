use bench_common::grpc::greeter::{HelloRequest, greeter_client::GreeterClient};
use bench_common::{BenchResult, ClientArgs, grpc};
use clap::Parser;
use h3_io_bench::Options;
use quinn::{ClientConfig, Endpoint, crypto::rustls::QuicClientConfig};
use rustls::pki_types::{CertificateDer, pem::PemObject};
use std::net::SocketAddr;
use std::num::NonZeroU64;
use std::sync::Arc;
use std::time::Duration;
use tonic_h3::{Error, H3Channel, quinn::H3QuinnConnector};

#[derive(Parser)]
struct Client {
    #[command(flatten)]
    options: Options,
    #[command(flatten)]
    client: ClientArgs,
    #[arg(long)]
    connect: SocketAddr,
    #[arg(long)]
    warmup: u64,
    #[arg(long)]
    duration: NonZeroU64,
}

fn main() -> Result<(), Error> {
    let args = Client::parse();
    args.client.validate_workload(false)?;
    args.options.runtime()?.block_on(run(args))
}

async fn run(args: Client) -> Result<(), Error> {
    let opts = args.options;
    let mut roots = rustls::RootCertStore::empty();
    roots.add(CertificateDer::from_pem_file(&opts.cert)?)?;
    let mut tls = rustls::ClientConfig::builder_with_provider(
        rustls::crypto::aws_lc_rs::default_provider().into(),
    )
    .with_protocol_versions(&[&rustls::version::TLS13])?
    .with_root_certificates(roots)
    .with_no_client_auth();
    tls.alpn_protocols = vec![b"h3".to_vec()];
    let bind = if args.connect.is_ipv4() {
        "0.0.0.0:0"
    } else {
        "[::]:0"
    };
    let mut endpoint = Endpoint::client(bind.parse()?)?;
    endpoint.set_default_client_config(ClientConfig::new(Arc::new(QuicClientConfig::try_from(
        tls,
    )?)));
    let uri: http::Uri = format!("https://{}", args.connect).parse()?;
    let connections = opts.connections.get();
    let depth = opts.in_flight.get();
    let mut clients = Vec::with_capacity(connections);
    // H3 channels connect lazily. Establish and verify each one before starting the clock.
    tokio::time::timeout(Duration::from_secs(15), async {
        for _ in 0..connections {
            let connector =
                H3QuinnConnector::new(uri.clone(), "rdma-bench".into(), endpoint.clone());
            let mut client = GreeterClient::new(H3Channel::new(connector, uri.clone(), None));
            let reply = client
                .say_hello(HelloRequest {
                    name: "probe".into(),
                })
                .await?;
            if reply.into_inner().message != "Hello probe" {
                return Err("unexpected HTTP/3 Greeter response".into());
            }
            clients.push(client);
        }
        Ok::<_, Error>(())
    })
    .await??;
    let measurement = grpc::measure(
        clients,
        opts.payload,
        depth,
        args.warmup,
        args.duration.get(),
        args.client.target_rps.map(NonZeroU64::get),
        true,
    )
    .await;
    endpoint.close(0u32.into(), b"client done");
    let measurement = measurement?;
    if endpoint.stats().outgoing_handshakes != connections as u64 {
        return Err("unexpected QUIC reconnect during benchmark".into());
    }
    let mut result = BenchResult::<()>::new(
        "h3",
        &opts.mode,
        &opts.transport,
        connections,
        opts.threads.get(),
        depth,
        measurement,
    );
    result.flavor = Some("h3-quinn");
    result.print(args.client.report)?;
    Ok(())
}
