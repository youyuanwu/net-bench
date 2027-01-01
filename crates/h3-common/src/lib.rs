//! Shared gRPC over HTTP/3 setup for kernel UDP and DPDK endpoints.

use bench_common::grpc::BenchGreeter;
use bench_common::grpc::greeter::{
    HelloRequest, greeter_client::GreeterClient, greeter_server::GreeterServer,
};
use h3_util::{client::H3Connector, server::H3Acceptor};
use http::Uri;
use quinn::crypto::rustls::{QuicClientConfig, QuicServerConfig};
use quinn::{ClientConfig, Endpoint, ServerConfig};
use rustls::pki_types::{CertificateDer, PrivateKeyDer, pem::PemObject};
use std::net::SocketAddr;
use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::signal::unix::{SignalKind, signal};
use tonic::service::Routes;
use tonic_h3::quinn::{H3QuinnAcceptor, H3QuinnConnector};
use tonic_h3::{Error, H3Channel, server::H3Router};

// Streams can still be awaiting ACKs after their RPC completes.
pub fn stream_credit(depth: usize) -> u64 {
    depth.saturating_mul(2).max(100) as u64
}

pub fn client_tls(cert: &Path) -> Result<rustls::ClientConfig, Error> {
    let mut roots = rustls::RootCertStore::empty();
    roots.add(CertificateDer::from_pem_file(cert)?)?;
    let mut tls = rustls::ClientConfig::builder_with_provider(
        rustls::crypto::aws_lc_rs::default_provider().into(),
    )
    .with_protocol_versions(&[&rustls::version::TLS13])?
    .with_root_certificates(roots)
    .with_no_client_auth();
    tls.alpn_protocols = vec![b"h3".to_vec()];
    Ok(tls)
}

pub fn server_tls(cert: &Path, key: &Path) -> Result<rustls::ServerConfig, Error> {
    let mut tls = rustls::ServerConfig::builder_with_provider(
        rustls::crypto::aws_lc_rs::default_provider().into(),
    )
    .with_protocol_versions(&[&rustls::version::TLS13])?
    .with_no_client_auth()
    .with_single_cert(
        vec![CertificateDer::from_pem_file(cert)?],
        PrivateKeyDer::from_pem_file(key)?,
    )?;
    tls.alpn_protocols = vec![b"h3".to_vec()];
    Ok(tls)
}

// A channel normally reconnects after GOAWAY. Never replace a benchmark
// connection during warmup or measurement, even through a cloned handle.
#[derive(Clone)]
pub struct Once<C>(Arc<Mutex<Option<C>>>);

impl<C: H3Connector> H3Connector for Once<C> {
    type CONN = C::CONN;
    type OS = C::OS;
    type SS = C::SS;
    type RS = C::RS;
    type BS = C::BS;

    async fn connect(&self) -> Result<Self::CONN, Error> {
        let connector = self
            .0
            .lock()
            .expect("connector lock poisoned")
            .take()
            .ok_or("unexpected QUIC reconnect during benchmark")?;
        connector.connect().await
    }
}

pub async fn connect<C: H3Connector>(
    uri: Uri,
    connector: C,
    connections: usize,
) -> Result<Vec<GreeterClient<H3Channel<Once<C>>>>, Error> {
    // H3 channels connect lazily. Verify every channel before timing.
    tokio::time::timeout(Duration::from_secs(15), async {
        let mut clients = Vec::with_capacity(connections);
        for _ in 0..connections {
            let once = Once(Arc::new(Mutex::new(Some(connector.clone()))));
            let mut client = GreeterClient::new(H3Channel::new(once, uri.clone(), None));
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
        Ok(clients)
    })
    .await?
}

pub async fn serve(
    acceptor: impl H3Acceptor,
    local: SocketAddr,
    backend: &'static str,
) -> Result<(), Error> {
    let router = H3Router::new(Routes::new(GreeterServer::new(BenchGreeter)));
    let mut terminate = signal(SignalKind::terminate())?;
    bench_common::lifecycle::ready(backend, local)?;
    router
        .serve_with_shutdown(acceptor, async {
            terminate.recv().await;
        })
        .await
}

pub fn quinn_connector(
    endpoint: &mut Endpoint,
    uri: Uri,
    cert: &Path,
) -> Result<H3QuinnConnector, Error> {
    endpoint.set_default_client_config(ClientConfig::new(Arc::new(QuicClientConfig::try_from(
        client_tls(cert)?,
    )?)));
    Ok(H3QuinnConnector::new(
        uri,
        "rdma-bench".into(),
        endpoint.clone(),
    ))
}

pub fn quinn_server(cert: &Path, key: &Path, depth: usize) -> Result<ServerConfig, Error> {
    let mut config = ServerConfig::with_crypto(Arc::new(QuicServerConfig::try_from(server_tls(
        cert, key,
    )?)?));
    let mut transport = quinn::TransportConfig::default();
    transport.max_concurrent_bidi_streams(stream_credit(depth).try_into()?);
    config.transport_config(Arc::new(transport));
    Ok(config)
}

pub async fn serve_quinn(endpoint: Endpoint, backend: &'static str) -> Result<(), Error> {
    let acceptor = H3QuinnAcceptor::new(endpoint.clone());
    let result = serve(acceptor, endpoint.local_addr()?, backend).await;
    endpoint.close(0u32.into(), b"server shutdown");
    endpoint.wait_idle().await;
    result
}
