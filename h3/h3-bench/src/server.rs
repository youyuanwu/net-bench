use bench_common::lifecycle;
use clap::Parser;
use h3_io_bench::{Options, Transport};
use quinn::Endpoint;
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::Arc;
use tonic_h3::Error;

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

impl Server {
    async fn run(&self) -> Result<(), Error> {
        match self.options.transport {
            Transport::Quinn => {
                let config = h3_common::quinn_server(
                    &self.options.cert,
                    &self.key,
                    self.options.in_flight.get(),
                )?;
                h3_common::serve_quinn(Endpoint::server(config, self.bind)?, "h3").await
            }
            Transport::S2n => {
                use tonic_h3::s2n::{s2n_quic, server::H3S2nAcceptor};
                let tls = s2n_quic::provider::tls::rustls::Server::from(h3_common::server_tls(
                    &self.options.cert,
                    &self.key,
                )?);
                let limits = s2n_quic::provider::limits::Limits::new()
                    .with_max_open_remote_bidirectional_streams(self.options.stream_credit())?;
                let server = s2n_quic::Server::builder()
                    .with_tls(tls)?
                    .with_limits(limits)?
                    .with_io(self.bind)?
                    .start()?;
                let local = server.local_addr()?;
                h3_common::serve(H3S2nAcceptor::new(server), local, "h3").await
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
                let result = h3_common::serve(acceptor, local, "h3").await;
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
                let result = h3_common::serve(acceptor.clone(), local, "h3").await;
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
