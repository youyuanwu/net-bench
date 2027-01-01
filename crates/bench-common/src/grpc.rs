//! The same Greeter RPC on HTTP/2 and HTTP/3 channels and queue-local TCP streams.

use crate::load::{RateSchedule, per_conn_rate};
use crate::{ConnectionMeasurement, Measurement, RunMeasurement, spawn_resource_sampler};
use greeter::greeter_client::GreeterClient;
use greeter::greeter_server::{Greeter, GreeterServer};
use greeter::{HelloReply, HelloRequest};
use hyper::body::{Body as HttpBody, Bytes};
use hyper::client::conn::http2;
use hyper_util::rt::{TokioExecutor, TokioIo};
use hyper_util::service::TowerToHyperService;
use openssl::ssl::{Ssl, SslAcceptor, SslConnector, SslFiletype, SslMethod};
use openssl::x509::X509;
use std::io;
use std::net::SocketAddr;
use std::path::Path;
use std::pin::Pin;
use std::sync::{Arc, Mutex};
use std::task::{Context, Poll};
use std::time::{Duration, Instant};
use tokio::io::{AsyncRead, AsyncWrite, ReadBuf};
use tokio::task::JoinSet;
use tokio_openssl::SslStream;
use tokio_util::task::TaskTracker;
use tonic::body::Body;
use tonic::client::GrpcService;
use tonic::transport::{Channel, Endpoint};
use tonic::{Request, Response, Status};

pub mod greeter {
    tonic::include_proto!("greeter");
}

pub struct BenchGreeter;

#[tonic::async_trait]
impl Greeter for BenchGreeter {
    async fn say_hello(
        &self,
        request: Request<HelloRequest>,
    ) -> Result<Response<HelloReply>, Status> {
        let name = request.into_inner().name;
        Ok(Response::new(HelloReply {
            message: format!("Hello {name}"),
        }))
    }
}

pub fn build_acceptor(cert: &Path, key: &Path) -> io::Result<SslAcceptor> {
    let mut builder = SslAcceptor::mozilla_intermediate_v5(SslMethod::tls_server())?;
    builder.set_certificate_file(cert, SslFiletype::PEM)?;
    builder.set_private_key_file(key, SslFiletype::PEM)?;
    builder.check_private_key()?;
    builder.set_alpn_protos(b"\x02h2")?;
    Ok(builder.build())
}

pub fn build_connector(cert: &Path) -> io::Result<SslConnector> {
    let mut builder = SslConnector::builder(SslMethod::tls_client())?;
    builder
        .cert_store_mut()
        .add_cert(X509::from_pem(&std::fs::read(cert)?)?)?;
    builder.set_alpn_protos(b"\x02h2")?;
    Ok(builder.build())
}

// These transports submit accepted writes to their driver immediately. Like
// TokioRdmaStream, give OpenSSL socket-style flush semantics: BIO_CTRL_FLUSH
// cannot retry a pending ACK/completion. Shutdown still drains the transport.
struct Submitted<S>(S);

impl<S: AsyncRead + Unpin> AsyncRead for Submitted<S> {
    fn poll_read(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &mut ReadBuf<'_>,
    ) -> Poll<io::Result<()>> {
        Pin::new(&mut self.0).poll_read(cx, buf)
    }
}

impl<S: AsyncWrite + Unpin> AsyncWrite for Submitted<S> {
    fn poll_write(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &[u8],
    ) -> Poll<io::Result<usize>> {
        Pin::new(&mut self.0).poll_write(cx, buf)
    }

    fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        match Pin::new(&mut self.0).poll_flush(cx) {
            Poll::Pending => Poll::Ready(Ok(())),
            ready => ready,
        }
    }

    fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.0).poll_shutdown(cx)
    }
}

pub async fn serve(
    stream: impl AsyncRead + AsyncWrite + Unpin,
    acceptor: SslAcceptor,
) -> io::Result<()> {
    let mut tls = SslStream::new(Ssl::new(acceptor.context())?, Submitted(stream))?;
    Pin::new(&mut tls)
        .accept()
        .await
        .map_err(io::Error::other)?;
    let service = TowerToHyperService::new(GreeterServer::new(BenchGreeter));
    hyper::server::conn::http2::Builder::new(TokioExecutor::new())
        .serve_connection(TokioIo::new(tls), service)
        .await
        .map_err(io::Error::other)
}

async fn handshake<S: AsyncRead + AsyncWrite + Unpin>(
    stream: S,
    connector: &SslConnector,
) -> io::Result<TokioIo<SslStream<Submitted<S>>>> {
    let ssl = connector.configure()?.into_ssl("rdma-bench")?;
    let mut tls = SslStream::new(ssl, Submitted(stream))?;
    Pin::new(&mut tls)
        .connect()
        .await
        .map_err(io::Error::other)?;
    Ok(TokioIo::new(tls))
}

// Channel drops asynchronously. Retire HTTP/2 tasks before stopping the
// underlying transport driver, especially for rsocket.
#[derive(Clone)]
struct SharedExecutor(TaskTracker);

impl<F: Future<Output = ()> + Send + 'static> hyper::rt::Executor<F> for SharedExecutor {
    fn execute(&self, future: F) {
        self.0.spawn(future);
    }
}

pub struct Channels {
    clients: Vec<GreeterClient<Channel>>,
    tasks: TaskTracker,
}

impl Channels {
    pub async fn measure(
        self,
        payload: usize,
        depth: usize,
        warmup: u64,
        duration: u64,
        target_rps: Option<u64>,
    ) -> io::Result<Measurement> {
        let result = measure(
            self.clients,
            payload,
            depth,
            warmup,
            duration,
            target_rps,
            true,
        )
        .await?;
        self.tasks.close();
        self.tasks.wait().await;
        Ok(result)
    }
}

/// The transport owns the connection cohort. Never reconnect through kernel TCP.
pub async fn channels(
    streams: Vec<impl AsyncRead + AsyncWrite + Unpin + Send + 'static>,
    address: SocketAddr,
    cert: &Path,
) -> io::Result<Channels> {
    let connector = build_connector(cert)?;
    let tasks = TaskTracker::new();
    let endpoint = Endpoint::from_shared(format!("https://{address}"))
        .map_err(io::Error::other)?
        .executor(SharedExecutor(tasks.clone()));
    let mut clients = Vec::with_capacity(streams.len());
    for stream in streams {
        let mut io = Some(handshake(stream, &connector).await?);
        let channel = endpoint
            .connect_with_connector(tower::service_fn(move |_| {
                std::future::ready(
                    io.take()
                        .ok_or_else(|| io::Error::other("gRPC stream already used")),
                )
            }))
            .await
            .map_err(io::Error::other)?;
        clients.push(GreeterClient::new(channel));
    }
    Ok(Channels { clients, tasks })
}

pub async fn measure<T>(
    clients: Vec<GreeterClient<T>>,
    payload: usize,
    depth: usize,
    warmup: u64,
    duration: u64,
    target_rps: Option<u64>,
    fail_fast: bool,
) -> io::Result<Measurement>
where
    T: GrpcService<Body> + Clone + Send + 'static,
    T::Future: Send,
    T::Error: Into<tonic::codegen::StdError> + Send,
    T::ResponseBody: HttpBody<Data = Bytes> + Send + 'static,
    <T::ResponseBody as HttpBody>::Error: Into<tonic::codegen::StdError> + Send,
{
    let origin = Instant::now();
    let schedule = per_conn_rate(target_rps, clients.len()).map(|r| RateSchedule::new(r, origin));
    let start = origin + Duration::from_secs(warmup);
    let end = start + Duration::from_secs(duration);
    let sampler = spawn_resource_sampler(start, end);
    let results = run(clients, payload, depth, start, end, schedule, fail_fast).await?;
    Ok(Measurement::from_run(
        results,
        duration,
        payload,
        target_rps,
        sampler.await??,
    ))
}

async fn run<T>(
    clients: Vec<GreeterClient<T>>,
    payload: usize,
    depth: usize,
    start: Instant,
    end: Instant,
    schedule: Option<RateSchedule>,
    fail_fast: bool,
) -> io::Result<RunMeasurement>
where
    T: GrpcService<Body> + Clone + Send + 'static,
    T::Future: Send,
    T::Error: Into<tonic::codegen::StdError> + Send,
    T::ResponseBody: HttpBody<Data = Bytes> + Send + 'static,
    <T::ResponseBody as HttpBody>::Error: Into<tonic::codegen::StdError> + Send,
{
    let payload = "x".repeat(payload);
    // Paced RPCs use one continuous schedule across warmup and measurement.
    if schedule.is_none() && Instant::now() < start {
        let mut tasks = JoinSet::new();
        for client in &clients {
            for _ in 0..depth {
                let mut client = client.clone();
                let name = payload.clone();
                tasks.spawn(async move {
                    while Instant::now() < start {
                        let result = client.say_hello(HelloRequest { name: name.clone() }).await;
                        if fail_fast {
                            result.map_err(io::Error::other)?;
                        }
                    }
                    io::Result::Ok(())
                });
            }
        }
        while let Some(done) = tasks.join_next().await {
            done??;
        }
    }

    let connections = clients.len();
    // Allocate all histograms before launching the first measured RPC.
    let slots: Vec<_> = (0..connections)
        .map(|conn| {
            (0..depth)
                .map(|_| ConnectionMeasurement::new(conn))
                .collect::<Vec<_>>()
        })
        .collect();
    let mut tasks = JoinSet::new();
    for (conn, (client, slots)) in clients.into_iter().zip(slots).enumerate() {
        // Each free RPC slot claims the next time on this connection.
        // Never hold the schedule lock while sleeping or executing the RPC.
        let schedule = schedule.clone().map(|s| Arc::new(Mutex::new(s)));
        for mut sample in slots {
            let mut client = client.clone();
            let name = payload.clone();
            let schedule = schedule.clone();
            tasks.spawn(async move {
                while Instant::now() < end {
                    let sent = if let Some(schedule) = &schedule {
                        let due = schedule
                            .lock()
                            .expect("gRPC rate schedule poisoned")
                            .issue();
                        if due > Instant::now() {
                            tokio::time::sleep_until(due.min(end).into()).await;
                        }
                        if Instant::now() >= end {
                            break;
                        }
                        due
                    } else {
                        Instant::now()
                    };
                    let result = client.say_hello(HelloRequest { name: name.clone() }).await;
                    let done = Instant::now();
                    let measured = schedule.is_none() || (start..end).contains(&done);
                    match result {
                        Ok(_) if measured => {
                            sample.record_or_count_error(done.duration_since(sent));
                        }
                        Ok(_) => {}
                        Err(e) if fail_fast => return Err(io::Error::other(e)),
                        Err(e) => {
                            tracing::trace!(conn, error = %e, "RPC failed");
                            if measured {
                                sample.record_error();
                            }
                        }
                    }
                }
                Ok(sample)
            });
        }
    }
    RunMeasurement::collect(connections, tasks).await
}

// Tonic Channel requires Send I/O. Only the HTTP/2 request handles can leave
// the LocalSet; the connection and all socket access stay on the owning queue.
#[derive(Clone)]
struct QueueExecutor(TaskTracker);

impl<F: Future<Output = ()> + 'static> hyper::rt::Executor<F> for QueueExecutor {
    fn execute(&self, future: F) {
        self.0.spawn_local(future);
    }
}

pub(crate) struct QueueClients {
    senders: Vec<http2::SendRequest<Body>>,
    drivers: JoinSet<hyper::Result<()>>,
    tasks: TaskTracker,
    origin: hyper::Uri,
}

impl QueueClients {
    pub async fn connect(
        streams: Vec<impl AsyncRead + AsyncWrite + Unpin + 'static>,
        address: SocketAddr,
        cert: &Path,
    ) -> io::Result<Self> {
        let connector = build_connector(cert)?;
        let origin = format!("https://{address}")
            .parse()
            .map_err(io::Error::other)?;
        let mut senders = Vec::with_capacity(streams.len());
        let mut drivers = JoinSet::new();
        let tasks = TaskTracker::new();
        for stream in streams {
            let tls = handshake(stream, &connector).await?;
            let (sender, driver) = http2::handshake(QueueExecutor(tasks.clone()), tls)
                .await
                .map_err(io::Error::other)?;
            drivers.spawn_local(driver);
            senders.push(sender);
        }
        Ok(Self {
            senders,
            drivers,
            tasks,
            origin,
        })
    }

    pub async fn measure(
        mut self,
        payload: usize,
        depth: usize,
        start: Instant,
        end: Instant,
        schedule: Option<RateSchedule>,
    ) -> io::Result<RunMeasurement> {
        let clients = self
            .senders
            .into_iter()
            .map(|sender| {
                let service = tower::service_fn(move |request| {
                    let mut sender = sender.clone();
                    async move { sender.send_request(request).await.map(|r| r.map(Body::new)) }
                });
                GreeterClient::with_origin(service, self.origin.clone())
            })
            .collect();
        let results = run(clients, payload, depth, start, end, schedule, true).await?;
        let errors = results.errors();
        if errors != 0 {
            return Err(io::Error::other(format!(
                "{errors} gRPC latency recording errors"
            )));
        }
        while let Some(done) = self.drivers.join_next().await {
            done?.map_err(io::Error::other)?;
        }
        self.tasks.close();
        self.tasks.wait().await;
        Ok(results)
    }
}

#[tokio::test]
async fn shared_and_queue_clients_multiplex_tls_rpcs_and_drain() -> io::Result<()> {
    use tokio::io::{SimplexStream, join, split};

    let dir = tempfile::tempdir()?;
    let cert = dir.path().join("cert.pem");
    let key = dir.path().join("key.pem");
    let output = std::process::Command::new("openssl")
        .current_dir(dir.path())
        .args([
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            "key.pem",
            "-out",
            "cert.pem",
            "-days",
            "1",
            "-subj",
            "/CN=rdma-bench",
            "-addext",
            "subjectAltName=DNS:rdma-bench",
            "-addext",
            "basicConstraints=critical,CA:FALSE",
        ])
        .output()?;
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let acceptor = build_acceptor(&cert, &key)?;
    let address = "192.0.2.1:50051".parse().unwrap();
    let run = async {
        for (local, paced) in [(false, false), (true, false), (false, true), (true, true)] {
            let mut servers = JoinSet::new();
            let mut streams = Vec::new();
            for _ in 0..2 {
                // Unlike dropping a DuplexStream, dropping the client read half
                // must not break the server's final TLS close_notify write.
                let (server_rx, client_tx) = split(SimplexStream::new_unsplit(4096));
                let (client_rx, server_tx) = split(SimplexStream::new_unsplit(4096));
                servers.spawn_local(serve(join(server_rx, server_tx), acceptor.clone()));
                streams.push(join(client_rx, client_tx));
            }
            if local && paced {
                let clients = QueueClients::connect(streams, address, &cert).await?;
                let start = Instant::now();
                // One overdue RPC per connection. Its scheduled time predates
                // measurement, but its reply arrives inside the window.
                let schedule = RateSchedule::new(1.0, start - Duration::from_millis(100));
                let results = clients
                    .measure(
                        64,
                        4,
                        start,
                        start + Duration::from_millis(250),
                        Some(schedule),
                    )
                    .await?;
                assert_eq!(results.completed(), 2);
                assert!(results.latency.min() >= 99_000);
            } else if local {
                let clients = QueueClients::connect(streams, address, &cert).await?;
                let start = Instant::now() + Duration::from_millis(50);
                let results = clients
                    .measure(8192, 4, start, start + Duration::from_millis(250), None)
                    .await?;
                assert!(results.completed() >= 8);
            } else {
                let clients = channels(streams, address, &cert).await?;
                let stats = clients
                    .measure(8192, 4, u64::from(paced), 1, paced.then_some(8))
                    .await?;
                if paced {
                    assert_eq!(stats.target_rps, Some(8.0));
                    assert_eq!(stats.total_requests, 8);
                } else {
                    assert!(stats.total_requests >= 8);
                }
                assert_eq!(stats.errors, 0);
            }
            while let Some(done) = servers.join_next().await {
                done??;
            }
        }
        io::Result::Ok(())
    };
    tokio::time::timeout(
        Duration::from_secs(10),
        tokio::task::LocalSet::new().run_until(run),
    )
    .await?
}
