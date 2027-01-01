use bench_common::grpc::{BenchGreeter, greeter::greeter_server::GreeterServer};
use bench_common::lifecycle;
use clap::Parser;
use h3_io_bench::Options;
use quinn::{Endpoint, ServerConfig, crypto::rustls::QuicServerConfig};
use rustls::pki_types::{CertificateDer, PrivateKeyDer, pem::PemObject};
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::Arc;
use tokio::signal::unix::{SignalKind, signal};
use tonic::service::Routes;
use tonic_h3::{Error, quinn::H3QuinnAcceptor, server::H3Router};

#[derive(Parser)]
struct Server {
    #[command(flatten)]
    options: Options,
    #[arg(long)]
    bind: SocketAddr,
    #[arg(long)]
    key: PathBuf,
}

fn main() -> Result<(), Error> {
    let args = Server::parse();
    args.options.runtime()?.block_on(run(args))
}

async fn run(args: Server) -> Result<(), Error> {
    let mut tls = rustls::ServerConfig::builder_with_provider(
        rustls::crypto::aws_lc_rs::default_provider().into(),
    )
    .with_protocol_versions(&[&rustls::version::TLS13])?
    .with_no_client_auth()
    .with_single_cert(
        vec![CertificateDer::from_pem_file(args.options.cert)?],
        PrivateKeyDer::from_pem_file(args.key)?,
    )?;
    tls.alpn_protocols = vec![b"h3".to_vec()];
    let mut config = ServerConfig::with_crypto(Arc::new(QuicServerConfig::try_from(tls)?));
    let mut transport = quinn::TransportConfig::default();
    // Completed streams can still be awaiting ACKs. Keep Quinn's default credit
    // for small loads and allow a second window for retiring streams at depth.
    let streams = args.options.in_flight.get().saturating_mul(2).max(100);
    transport.max_concurrent_bidi_streams(streams.try_into()?);
    config.transport_config(Arc::new(transport));
    let endpoint = Endpoint::server(config, args.bind)?;
    let acceptor = H3QuinnAcceptor::new(endpoint.clone());
    let router = H3Router::new(Routes::new(GreeterServer::new(BenchGreeter)));
    let mut terminate = signal(SignalKind::terminate())?;
    lifecycle::ready("h3", endpoint.local_addr()?)?;
    let result = router
        .serve_with_shutdown(acceptor, async {
            terminate.recv().await;
        })
        .await;
    endpoint.close(0u32.into(), b"server shutdown");
    endpoint.wait_idle().await;
    result?;
    lifecycle::shutdown()?;
    Ok(())
}
