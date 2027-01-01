use bench_common::grpc::greeter::{HelloRequest, greeter_client::GreeterClient};
use bench_common::{BenchResult, ClientArgs, Measurement, grpc};
use clap::Parser;
use h3_io_bench::{Options, Transport};
use h3_util::client::H3Connector;
use http::Uri;
use quinn::{ClientConfig, Endpoint, crypto::rustls::QuicClientConfig};
use rustls::pki_types::{CertificateDer, pem::PemObject};
use std::net::SocketAddr;
use std::num::NonZeroU64;
use std::sync::{Arc, Mutex};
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

// A channel normally reconnects after GOAWAY. Never replace a benchmark
// connection during warmup or measurement, even through a cloned handle.
#[derive(Clone)]
struct Once<C>(Arc<Mutex<Option<C>>>);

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

fn main() -> Result<(), Error> {
    let args = Client::parse();
    args.client.validate_workload(false)?;
    let measurement = args.options.runtime()?.block_on(args.run())?;
    let opts = &args.options;
    let flavor = opts.transport.flavor();
    let mut result = BenchResult::<()>::new(
        "h3",
        &opts.mode,
        flavor.trim_start_matches("h3-"),
        opts.connections.get(),
        opts.threads.get(),
        opts.in_flight.get(),
        measurement,
    );
    result.flavor = Some(flavor);
    result.print(args.client.report)?;
    Ok(())
}

impl Client {
    fn tls(&self) -> Result<rustls::ClientConfig, Error> {
        let mut roots = rustls::RootCertStore::empty();
        roots.add(CertificateDer::from_pem_file(&self.options.cert)?)?;
        let mut tls = rustls::ClientConfig::builder_with_provider(
            rustls::crypto::aws_lc_rs::default_provider().into(),
        )
        .with_protocol_versions(&[&rustls::version::TLS13])?
        .with_root_certificates(roots)
        .with_no_client_auth();
        tls.alpn_protocols = vec![b"h3".to_vec()];
        Ok(tls)
    }

    async fn measure<C: H3Connector>(&self, uri: Uri, connector: C) -> Result<Measurement, Error> {
        let opts = &self.options;
        let mut clients = Vec::with_capacity(opts.connections.get());
        // H3 channels connect lazily. Verify every channel before timing.
        tokio::time::timeout(Duration::from_secs(15), async {
            for _ in 0..opts.connections.get() {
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
            Ok::<_, Error>(())
        })
        .await??;
        Ok(grpc::measure(
            clients,
            opts.payload,
            opts.in_flight.get(),
            self.warmup,
            self.duration.get(),
            self.client.target_rps.map(NonZeroU64::get),
            true,
        )
        .await?)
    }

    async fn run(&self) -> Result<Measurement, Error> {
        let uri: Uri = format!("https://{}", self.connect).parse()?;
        let bind = if self.connect.is_ipv4() {
            "0.0.0.0:0"
        } else {
            "[::]:0"
        };
        match self.options.transport {
            Transport::Quinn => {
                let mut endpoint = Endpoint::client(bind.parse()?)?;
                endpoint.set_default_client_config(ClientConfig::new(Arc::new(
                    QuicClientConfig::try_from(self.tls()?)?,
                )));
                let connector =
                    H3QuinnConnector::new(uri.clone(), "rdma-bench".into(), endpoint.clone());
                let result = self.measure(uri, connector).await;
                endpoint.close(0u32.into(), b"client done");
                result
            }
            Transport::S2n => {
                use tonic_h3::s2n::{client::H3S2nConnector, s2n_quic};
                let tls = s2n_quic::provider::tls::rustls::Client::from(self.tls()?);
                let limits = s2n_quic::provider::limits::Limits::new()
                    .with_max_open_local_bidirectional_streams(self.options.stream_credit())?;
                let client = s2n_quic::Client::builder()
                    .with_tls(tls)?
                    .with_limits(limits)?
                    .with_io(bind)?
                    .start()?;
                let connector = H3S2nConnector::new(uri.clone(), "rdma-bench".into(), client);
                self.measure(uri, connector).await
            }
            Transport::Quiche => {
                use tonic_h3::quiche::{H3QuicheClientConfig, H3QuicheConnector};
                // BoringSSL reads the trust file when creating the QUIC context.
                if std::env::var_os("SSL_CERT_FILE").as_deref()
                    != Some(self.options.cert.as_os_str())
                {
                    return Err("Quiche requires SSL_CERT_FILE to match --cert".into());
                }
                let config = H3QuicheClientConfig::default();
                let connector = H3QuicheConnector::new(uri.clone(), "rdma-bench".into(), config);
                self.measure(uri, connector).await
            }
            Transport::Msquic => {
                use tonic_h3::msquic::{client::H3MsQuicConnector, msquic_h3::msquic};
                let reg = Arc::new(self.options.msquic_registration()?);
                let config = Arc::new(reg.open_configuration(
                    &[msquic::BufferRef::from("h3")],
                    Some(&self.options.msquic_settings()?),
                )?);
                config.load_credential(
                    &msquic::CredentialConfig::new_client().set_ca_certificate_file(
                        self.options
                            .cert
                            .to_str()
                            .ok_or("non-UTF8 certificate path")?
                            .into(),
                    ),
                )?;
                let connector = H3MsQuicConnector::new(config.clone(), reg.clone(), uri.clone());
                let result = self.measure(uri, connector).await;
                reg.shutdown();
                reg.wait_idle().await;
                drop(config);
                result
            }
        }
    }
}
