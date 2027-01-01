use bench_common::grpc::{BenchGreeter, greeter::greeter_server::GreeterServer};
use bench_common::lifecycle;
use clap::Parser;
use h3_io_bench::{Options, Transport};
use h3_util::server::H3Acceptor;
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
    args.options.runtime()?.block_on(args.run())?;
    lifecycle::shutdown()?;
    Ok(())
}

async fn serve(acceptor: impl H3Acceptor, local: SocketAddr) -> Result<(), Error> {
    let router = H3Router::new(Routes::new(GreeterServer::new(BenchGreeter)));
    let mut terminate = signal(SignalKind::terminate())?;
    lifecycle::ready("h3", local)?;
    router
        .serve_with_shutdown(acceptor, async {
            terminate.recv().await;
        })
        .await
}

impl Server {
    fn tls(&self) -> Result<rustls::ServerConfig, Error> {
        let mut tls = rustls::ServerConfig::builder_with_provider(
            rustls::crypto::aws_lc_rs::default_provider().into(),
        )
        .with_protocol_versions(&[&rustls::version::TLS13])?
        .with_no_client_auth()
        .with_single_cert(
            vec![CertificateDer::from_pem_file(&self.options.cert)?],
            PrivateKeyDer::from_pem_file(&self.key)?,
        )?;
        tls.alpn_protocols = vec![b"h3".to_vec()];
        Ok(tls)
    }

    async fn run(&self) -> Result<(), Error> {
        match self.options.transport {
            Transport::Quinn => {
                let mut config =
                    ServerConfig::with_crypto(Arc::new(QuicServerConfig::try_from(self.tls()?)?));
                let mut transport = quinn::TransportConfig::default();
                transport.max_concurrent_bidi_streams(self.options.stream_credit().try_into()?);
                config.transport_config(Arc::new(transport));
                let endpoint = Endpoint::server(config, self.bind)?;
                let acceptor = H3QuinnAcceptor::new(endpoint.clone());
                let result = serve(acceptor, endpoint.local_addr()?).await;
                endpoint.close(0u32.into(), b"server shutdown");
                endpoint.wait_idle().await;
                result
            }
            Transport::S2n => {
                use tonic_h3::s2n::{s2n_quic, server::H3S2nAcceptor};
                let tls = s2n_quic::provider::tls::rustls::Server::from(self.tls()?);
                let limits = s2n_quic::provider::limits::Limits::new()
                    .with_max_open_remote_bidirectional_streams(self.options.stream_credit())?;
                let server = s2n_quic::Server::builder()
                    .with_tls(tls)?
                    .with_limits(limits)?
                    .with_io(self.bind)?
                    .start()?;
                let local = server.local_addr()?;
                serve(H3S2nAcceptor::new(server), local).await
            }
            Transport::Quiche => {
                use tonic_h3::quiche::{H3QuicheAcceptor, H3QuicheServerConfig};
                let mut config = H3QuicheServerConfig {
                    cert_path: self
                        .options
                        .cert
                        .to_str()
                        .ok_or("non-UTF8 certificate path")?
                        .into(),
                    key_path: self.key.to_str().ok_or("non-UTF8 private key path")?.into(),
                    ..Default::default()
                };
                config.settings.initial_max_streams_bidi = self.options.stream_credit();
                let socket = tokio::net::UdpSocket::bind(self.bind).await?;
                let local = socket.local_addr()?;
                let acceptor = H3QuicheAcceptor::new(socket, &config)?;
                let endpoint = acceptor.endpoint();
                let result = serve(acceptor, local).await;
                endpoint.close(h3::error::Code::H3_NO_ERROR, b"server shutdown");
                endpoint.wait_idle().await;
                result
            }
            Transport::Msquic => {
                use tonic_h3::msquic::{
                    msquic_h3::{Listener, msquic},
                    server::H3MsQuicAcceptor,
                };
                let reg = self.options.msquic_registration()?;
                let alpn = [msquic::BufferRef::from("h3")];
                let config = Arc::new(
                    reg.open_configuration(&alpn, Some(&self.options.msquic_settings()?))?,
                );
                let files = msquic::CertificateFile::new(
                    self.key.to_str().ok_or("non-UTF8 private key path")?.into(),
                    self.options
                        .cert
                        .to_str()
                        .ok_or("non-UTF8 certificate path")?
                        .into(),
                );
                config.load_credential(
                    &msquic::CredentialConfig::new()
                        .set_credential(msquic::Credential::CertificateFile(files)),
                )?;
                let listener = Listener::new(&reg, config.clone(), &alpn, Some(self.bind))?;
                let local = listener
                    .get_ref()
                    .get_local_addr()?
                    .as_socket()
                    .ok_or("missing MsQuic address")?;
                let acceptor = H3MsQuicAcceptor::new(listener);
                let result = serve(acceptor.clone(), local).await;
                acceptor.shutdown().await;
                reg.shutdown();
                drop(acceptor);
                reg.wait_idle().await;
                drop(config);
                result
            }
        }
    }
}
