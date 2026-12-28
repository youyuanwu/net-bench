//! Shared stream server with v3 and rsocket adapters. Only setup is dynamic;
//! the workload runs on each concrete Tokio stream.

use std::net::SocketAddr;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use futures_util::StreamExt;
use rdma_io::v3::stream::{
    CreditRingConfig, CreditRingStream, DEFAULT_RING_MAX_MESSAGE_SIZE, ReadRingConfig,
    ReadRingStream, RrsocketConfig, RrsocketDriver, RrsocketStream, SendRecvConfig, SendRecvStream,
    StreamAbort, StreamRole,
};
use rdma_io::v3::{CompletionMode, DriverHandle, QueueDepths, RdmaDriver, TokioReactor};
use rdma_io_rsocket::{RSocketDriver, RSocketDriverMode, RSocketHandle};
use rdma_io_tonic::{RdmaConnector, RdmaIncoming, TokioRdmaStream};
use tokio::io::{AsyncRead, AsyncWrite};
use tokio::sync::watch;
use tokio::task::JoinSet;
use tokio::time::{Instant, timeout_at};
use tokio_util::sync::CancellationToken;
use tonic::transport::server::Connected;

use crate::common::{ClientOpts, ServerOpts};
use crate::{echo, grpc, h1};

type BenchResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, clap::ValueEnum, serde::Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum PollMode {
    Fd,
    #[default]
    SharedFd,
    BusyPoll,
    Blocking,
}

pub fn validate(
    mode: &str,
    transport: &str,
    size: usize,
    queue: usize,
    completion: Option<PollMode>,
) -> BenchResult {
    if transport == "rsocket" {
        if !matches!(mode, "stream-echo" | "rh2") {
            return Err("rsocket requires --mode stream-echo or rh2".into());
        }
        completion.unwrap_or_default().rsocket_mode()?;
        if queue != 0 || size != DEFAULT_RING_MAX_MESSAGE_SIZE {
            return Err("rsocket does not use ring settings".into());
        }
        return Ok(());
    }
    if completion == Some(PollMode::Blocking) {
        return Err("blocking requires --transport rsocket".into());
    }
    if completion == Some(PollMode::BusyPoll) && !matches!(mode, "stream-echo" | "rh2") {
        return Err("busy-poll requires --mode stream-echo or rh2".into());
    }
    if !matches!(mode, "rh1" | "rh2" | "stream-echo") {
        if transport == "rrsocket" {
            return Err("rrsocket requires --mode stream-echo, rh1 or rh2".into());
        }
        if mode == "echo" && transport != "tcp" {
            return Err("raw RDMA echo was retired; use --mode stream-echo".into());
        }
        if completion.is_some() {
            return Err("--completion-mode requires rh1, rh2 or stream-echo".into());
        }
        return Ok(());
    }
    if transport == "rrsocket" {
        if queue != 0 || size != DEFAULT_RING_MAX_MESSAGE_SIZE {
            return Err("rrsocket does not use fixed ring message or queue settings".into());
        }
        return Ok(());
    }
    if !matches!(transport, "send-recv" | "read-ring" | "credit-ring") {
        return Err("v3 streams require an RDMA transport".into());
    }
    if transport != "send-recv" && size != DEFAULT_RING_MAX_MESSAGE_SIZE {
        return Err("v3 rings require --ring-max-msg 4096".into());
    }
    let expected = match transport {
        "read-ring" => ReadRingConfig::default().send_pipeline,
        "credit-ring" => CreditRingConfig::default().send_window,
        _ => 0,
    };
    if queue != 0 && queue != expected {
        return Err(format!("{transport} requires --ring-queue-depth {expected}").into());
    }
    Ok(())
}

fn send_recv_config(mode: &str, depth: usize, payload: usize) -> rdma_io::Result<SendRecvConfig> {
    let mut config = SendRecvConfig::for_depth(depth)?;
    if mode == "stream-echo" {
        if payload == 0 {
            return Err(rdma_io::Error::InvalidArg(
                "empty stream-echo payload".into(),
            ));
        }
        // Echo writes at most one request at a time. Larger requests still
        // use the standard stream fragmentation limit.
        let size = payload.min(config.send.buffer_size);
        config.send.buffer_size = size;
        config.recv.buffer_size = size;
    }
    Ok(config)
}

impl PollMode {
    fn rsocket_mode(self) -> BenchResult<RSocketDriverMode> {
        match self {
            Self::Blocking => Ok(RSocketDriverMode::Blocking),
            Self::BusyPoll => Ok(RSocketDriverMode::BusyPoll),
            _ => Err("rsocket requires blocking or busy-poll completion".into()),
        }
    }

    fn driver_mode(
        self,
        role: StreamRole,
        transport: &str,
        connections: usize,
        depth: usize,
    ) -> BenchResult<CompletionMode> {
        match self {
            Self::Fd => return Ok(CompletionMode::Fd),
            Self::BusyPoll => {
                if transport == "read-ring" {
                    let limit = 1024 / (ReadRingConfig::default().recv_pipeline + 2);
                    if connections > limit {
                        return Err(format!(
                            "read-ring busy-poll supports at most {limit} connections"
                        )
                        .into());
                    }
                }
                return Ok(CompletionMode::BusyPoll);
            }
            Self::Blocking => return Err("blocking requires --transport rsocket".into()),
            Self::SharedFd => {}
        }
        if depth > i32::MAX as usize / 2 {
            return Err("--in-flight exceeds the CQ depth limit".into());
        }
        let (send, recv) = match transport {
            "send-recv" => {
                let slots = SendRecvConfig::for_depth(depth)?.queue_depths(role)?;
                (slots.send as usize, slots.recv as usize)
            }
            "read-ring" => {
                let ring = ReadRingConfig::default();
                (ring.send_pipeline + 1, ring.recv_pipeline + 2)
            }
            "credit-ring" => {
                let qp = CreditRingConfig::default().queue_depths()?;
                (qp.send as usize, qp.recv as usize)
            }
            "rrsocket" => {
                let qp = RrsocketConfig::default().queue_depths()?;
                (qp.send as usize, qp.recv as usize)
            }
            _ => return Err(format!("unsupported v3 transport: {transport}").into()),
        };
        let budget = |slots: usize| {
            slots
                .checked_mul(connections)
                .filter(|&n| (1..=i32::MAX as usize).contains(&n))
                .map(|n| n as u32)
                .ok_or("shared-fd requires a total CQ depth in 1..=2147483647 per direction")
        };
        Ok(CompletionMode::SharedFdSized(QueueDepths {
            send: budget(send)?,
            recv: budget(recv)?,
        }))
    }
}

const GRACE: Duration = Duration::from_secs(4);

async fn drain_rrsocket(
    progress: impl Future<Output = rdma_io::Result<()>>,
    released: impl Future<Output = std::time::Instant>,
) -> rdma_io::Result<()> {
    tokio::pin!(progress);
    let deadline = tokio::select! {
        biased;
        at = released => Instant::from_std(at) + GRACE,
        result = &mut progress => return result,
    };
    // timeout_at polls progress first. Never accept late success, but keep
    // a concrete transport error. Dropping an unfinished driver aborts its QP.
    match timeout_at(deadline, &mut progress).await {
        Ok(Err(error)) => Err(error),
        Ok(Ok(())) if Instant::now() < deadline => Ok(()),
        _ => Err(rdma_io::Error::Timeout("rrsocket gRPC drain after release")),
    }
}

pub(crate) struct Protocols {
    limit: usize,
    failed: CancellationToken,
    abort: CancellationToken,
    deadline: watch::Sender<Option<Instant>>,
    tasks: Mutex<Option<JoinSet<rdma_io::Result<()>>>>,
}

impl Protocols {
    fn new(limit: usize) -> Self {
        Self {
            limit,
            failed: CancellationToken::new(),
            abort: CancellationToken::new(),
            deadline: watch::channel(None).0,
            tasks: Mutex::new(Some(JoinSet::new())),
        }
    }

    pub(crate) fn measuring(&self, opts: &ClientOpts) -> BenchResult {
        let now = Instant::now();
        if self.deadline.borrow().is_some_and(|at| now >= at) {
            return Err("stream connection setup timed out".into());
        }
        let end = now
            .checked_add(Duration::from_secs(opts.warmup))
            .and_then(|at| at.checked_add(Duration::from_secs(opts.duration)))
            .and_then(|at| at.checked_add(GRACE))
            .ok_or("benchmark deadline overflow")?;
        self.deadline.send_replace(Some(end));
        Ok(())
    }

    async fn expired(&self) {
        let mut deadline = self.deadline.subscribe();
        loop {
            let current = *deadline.borrow_and_update();
            if let Some(at) = current {
                tokio::select! {
                    biased;
                    _ = tokio::time::sleep_until(at) => {
                        // Setup may have handed off to measurement since our last poll.
                        if *deadline.borrow() == Some(at) {
                            return;
                        }
                    }
                    result = deadline.changed() => result.expect("supervisor owns the deadline"),
                }
            } else {
                deadline
                    .changed()
                    .await
                    .expect("supervisor owns the deadline");
            }
        }
    }

    fn drive_rrsocket(
        &self,
        target: StreamAbort,
        connection: RrsocketDriver,
        drain: bool,
    ) -> rdma_io::Result<()> {
        if !drain {
            return self.drive(target, connection);
        }
        let released = connection.released();
        self.drive(
            target,
            drain_rrsocket(connection.drain_on_release(true), released),
        )
    }

    fn drive(
        &self,
        target: StreamAbort,
        progress: impl Future<Output = rdma_io::Result<()>> + Send + 'static,
    ) -> rdma_io::Result<()> {
        let abort = self.abort.clone();
        self.spawn(async move {
            tokio::select! {
                biased;
                _ = abort.cancelled() => {
                    target.abort();
                    Err(rdma_io::Error::ConnectionFault("stream supervision aborted"))
                }
                result = progress => result,
            }
        })
    }

    fn spawn(
        &self,
        progress: impl Future<Output = rdma_io::Result<()>> + Send + 'static,
    ) -> rdma_io::Result<()> {
        let mut tasks = self.tasks.lock().unwrap();
        let tasks = tasks.as_mut().ok_or(rdma_io::Error::ConnectionFault(
            "benchmark stopped accepting connections",
        ))?;
        // Reap before admitting a reconnect. JoinSet assigns each task a unique
        // identity and retains its result until it has been checked.
        while let Some(done) = tasks.try_join_next() {
            done.map_err(|_| rdma_io::Error::ConnectionFault("stream task failed"))??;
        }
        if tasks.len() >= self.limit || self.failed.is_cancelled() {
            self.failed.cancel();
            return Err(rdma_io::Error::ConnectionFault(
                "no stream supervision slot",
            ));
        }
        // Tokio catches task panics. Cancel the workload on either panic or Err.
        let cancel = self.failed.clone().drop_guard();
        tasks.spawn(async move {
            progress.await?;
            cancel.disarm();
            Ok(())
        });
        Ok(())
    }

    fn stop(&self) -> JoinSet<rdma_io::Result<()>> {
        self.tasks
            .lock()
            .unwrap()
            .take()
            .expect("stop admission once")
    }

    async fn finish(tasks: &mut JoinSet<rdma_io::Result<()>>) -> BenchResult {
        while let Some(done) = tasks.join_next().await {
            done??;
        }
        Ok(())
    }
}

async fn with_driver<T>(
    addr: SocketAddr,
    completion: CompletionMode,
    connections: usize,
    work: impl AsyncFnOnce(DriverHandle, Arc<Protocols>) -> BenchResult<T>,
) -> BenchResult<T> {
    if connections == 0 {
        return Err("v3 streams require at least one connection".into());
    }
    let ctx = tokio::time::timeout(
        Duration::from_secs(15),
        rdma_io::v3::resolve_context(&TokioReactor, addr),
    )
    .await
    .map_err(|_| "v3 context resolution timed out")??;
    let (handle, driver) = RdmaDriver::builder()
        .reactor(TokioReactor)
        .completion_mode(completion)
        .build(ctx)?;
    let protocols = Arc::new(Protocols::new(connections));
    let mut progress = tokio::spawn(driver.run());
    let result = {
        let work = work(handle.clone(), protocols.clone());
        tokio::pin!(work);
        let result = tokio::select! {
            biased;
            _ = protocols.expired() => Err("v3 setup or shutdown deadline exceeded".into()),
            _ = protocols.failed.cancelled() => Err("v3 stream supervision failed".into()),
            stopped = &mut progress => {
                protocols.abort.cancel();
                protocols.stop().shutdown().await;
                stopped??;
                return Err("v3 driver stopped during benchmark".into());
            }
            result = &mut work => result,
        };
        // Latch failure before dropping the owner requests graceful shutdown.
        if result.is_err() {
            protocols.abort.cancel();
        }
        result
    };
    let mut tasks = protocols.stop();
    let deadline = protocols.deadline.borrow().unwrap_or_else(Instant::now);
    let result = match result {
        Ok(_) if Instant::now() >= deadline => Err("v3 workload ended outside its deadline".into()),
        Ok(_) if protocols.failed.is_cancelled() => Err("v3 stream supervision failed".into()),
        Ok(value) => match timeout_at(deadline, Protocols::finish(&mut tasks)).await {
            Ok(Err(error)) => Err(error),
            Ok(Ok(())) if Instant::now() < deadline => Ok(value),
            _ => Err("v3 stream shutdown or retirement timed out".into()),
        },
        Err(error) => Err(error),
    };
    if result.is_err() {
        protocols.abort.cancel();
        // Signal stream-local aborts without waiting for an adapter to drop.
        // The benchmark owns the driver, so unresolved DMA can then escalate.
        let cleanup = async {
            while let Some(done) = tasks.join_next().await {
                match done {
                    Ok(Ok(())) => {}
                    Ok(Err(error)) => tracing::warn!(%error, "stream cleanup failed"),
                    Err(error) => tracing::warn!(%error, "stream task failed"),
                }
            }
        };
        if tokio::time::timeout(Duration::from_secs(1), cleanup)
            .await
            .is_err()
        {
            tasks.abort_all();
        }
        handle.abort();
        progress.await??;
        return result;
    }
    handle.shutdown();
    match timeout_at(deadline, &mut progress).await {
        Ok(stopped) => {
            stopped??;
            // timeout_at polls the join handle before its timer.
            if Instant::now() >= deadline {
                return Err("v3 driver shutdown timed out".into());
            }
        }
        Err(_) => {
            handle.abort();
            progress.await??;
            return Err("v3 driver shutdown timed out".into());
        }
    }
    result
}

async fn client<S, Fut>(
    open: impl Fn(SocketAddr) -> Fut + Clone + Send + Sync + 'static,
    opts: &ClientOpts,
    mode: &str,
    transport: &str,
    protocols: &Protocols,
) -> BenchResult<crate::common::BenchResult>
where
    Fut: Future<Output = rdma_io::Result<S>> + Send,
    S: AsyncRead + AsyncWrite + Send + Unpin + 'static,
    TokioRdmaStream<S>: From<S>,
{
    let connector = RdmaConnector::new(move |addr| {
        let open = open.clone();
        async move {
            // Retry only transport setup, never a failed HTTP/TLS handshake.
            crate::common::retry_connect("v3 stream", Duration::from_secs(15), || open(addr)).await
        }
    });
    match mode {
        "rh1" => h1::run_stream_client(connector, opts, transport, protocols).await,
        "rh2" => grpc::run_stream_client(connector, opts, transport, protocols).await,
        "stream-echo" => {
            use tonic_tls::Transport;
            let uri = format!("http://{}", opts.connect).parse()?;
            echo::run_stream_client(
                async || connector.connect(&uri).await,
                opts,
                transport,
                protocols,
            )
            .await
        }
        _ => Err(format!("unsupported stream mode: {mode}").into()),
    }
}

async fn with_rsocket<T>(
    connections: usize,
    mode: RSocketDriverMode,
    work: impl AsyncFnOnce(RSocketHandle, &Protocols) -> BenchResult<T>,
) -> BenchResult<T> {
    if connections == 0 {
        return Err("rsocket requires at least one connection".into());
    }
    let (handle, driver) = RSocketDriver::with_mode(mode)?;
    let supervisor = Protocols::new(connections);
    let mut progress = tokio::spawn(driver.run());
    let result = tokio::select! {
        biased;
        stopped = &mut progress => {
            stopped??;
            return Err("rsocket driver stopped during benchmark".into());
        }
        _ = supervisor.expired() => Err("rsocket benchmark deadline exceeded".into()),
        result = work(handle.clone(), &supervisor) => result,
    };
    handle.shutdown();
    let stopped = tokio::time::timeout(GRACE, progress)
        .await
        .map_err(|_| "rsocket driver shutdown timed out")?;
    stopped??;
    result
}

fn setup_deadline(opts: &ClientOpts) -> BenchResult<Instant> {
    (Instant::now() + Duration::from_secs(15))
        .checked_add(Duration::from_secs(opts.connections as u64))
        .ok_or_else(|| "stream setup deadline overflow".into())
}

pub async fn run_stream_client(opts: &ClientOpts, mode: &str, transport: &str) -> BenchResult {
    let addr = opts.connect;
    if transport == "rsocket" {
        let driver_mode = opts.completion_mode.rsocket_mode()?;
        let mut report = with_rsocket(opts.connections, driver_mode, async |handle, supervisor| {
            supervisor
                .deadline
                .send_replace(Some(setup_deadline(opts)?));
            let open = async || {
                crate::common::retry_connect("rsocket", Duration::from_secs(15), || {
                    handle.connect(addr)
                })
                .await
            };
            if mode == "rh2" {
                let mut streams = Vec::with_capacity(opts.connections);
                for _ in 0..opts.connections {
                    streams.push(open().await?);
                }
                let clients = bench_common::grpc::channels(streams, addr, &opts.cert).await?;
                supervisor.measuring(opts)?;
                let measurement = clients
                    .measure(
                        opts.payload,
                        opts.in_flight,
                        opts.warmup,
                        opts.duration,
                        opts.target_rps,
                    )
                    .await?;
                Ok(opts.result(mode, transport, opts.in_flight, measurement))
            } else {
                echo::run_stream_client(open, opts, transport, supervisor).await
            }
        })
        .await?;
        report.threading = Some(match driver_mode {
            RSocketDriverMode::Blocking => "blocking",
            RSocketDriverMode::BusyPoll => "shared",
        });
        if mode == "rh2" {
            report.tls_shutdown = Some("unobserved");
        }
        return print_result(report, opts);
    }
    let completion = opts.completion_mode.driver_mode(
        StreamRole::Connector,
        transport,
        opts.connections,
        opts.in_flight,
    )?;
    let mut report = with_driver(
        addr,
        completion,
        opts.connections,
        async |handle, protocols| {
            protocols.deadline.send_replace(Some(setup_deadline(opts)?));
            let supervisor = protocols.clone();
            match transport {
                "send-recv" => {
                    let config = send_recv_config(mode, opts.in_flight, opts.payload)?;
                    let open = move |addr| {
                        let driver = handle.clone();
                        let protocols = protocols.clone();
                        async move {
                            let (stream, connection) =
                                SendRecvStream::connect(&driver, addr, config).await?;
                            protocols.drive(stream.abort_handle(), connection)?;
                            Ok(stream)
                        }
                    };
                    client(open, opts, mode, transport, &supervisor).await
                }
                "read-ring" => {
                    let config = ReadRingConfig::default();
                    let open = move |addr| {
                        let driver = handle.clone();
                        let protocols = protocols.clone();
                        async move {
                            let (stream, connection) =
                                ReadRingStream::connect(&driver, addr, config).await?;
                            protocols.drive(stream.abort_handle(), connection)?;
                            Ok(stream)
                        }
                    };
                    client(open, opts, mode, transport, &supervisor).await
                }
                "credit-ring" => {
                    let config = CreditRingConfig::default();
                    let open = move |addr| {
                        let driver = handle.clone();
                        let protocols = protocols.clone();
                        async move {
                            let (stream, connection) =
                                CreditRingStream::connect(&driver, addr, config).await?;
                            protocols.drive(stream.abort_handle(), connection)?;
                            Ok(stream)
                        }
                    };
                    client(open, opts, mode, transport, &supervisor).await
                }
                "rrsocket" => {
                    let config = RrsocketConfig::default();
                    let drain = mode == "rh2";
                    let open = move |addr| {
                        let driver = handle.clone();
                        let protocols = protocols.clone();
                        async move {
                            let (stream, connection) =
                                RrsocketStream::connect(&driver, addr, config).await?;
                            protocols.drive_rrsocket(stream.abort_handle(), connection, drain)?;
                            Ok(stream)
                        }
                    };
                    client(open, opts, mode, transport, &supervisor).await
                }
                _ => Err(format!("unsupported v3 transport: {transport}").into()),
            }
        },
    )
    .await?;
    report.api_version = Some("v3");
    if matches!(mode, "rh1" | "rh2") {
        report.tls_shutdown = Some("unobserved");
    }
    print_result(report, opts)
}

fn print_result(mut report: crate::common::BenchResult, opts: &ClientOpts) -> BenchResult {
    report.completion_mode = Some(opts.completion_mode);
    let measured = &report.measurement;
    if measured.errors != 0 || measured.total_requests == 0 {
        return Err(format!(
            "invalid workload: {} requests, {} errors",
            measured.total_requests, measured.errors
        )
        .into());
    }
    report.print(opts.report)?;
    Ok(())
}

async fn serve<I>(
    incoming: I,
    opts: &ServerOpts,
    mode: &str,
    shutdown: impl Future<Output = ()>,
    supervisor: &Protocols,
) -> BenchResult
where
    I: tonic_tls::Incoming<Error = std::io::Error> + Unpin,
    I::Io: Connected,
{
    let stop = CancellationToken::new();
    let server = async {
        let signal = stop.cancelled();
        match mode {
            "rh1" => h1::run_stream_server(incoming, opts, signal).await,
            "rh2" => grpc::run_stream_server(incoming, opts, signal).await,
            "stream-echo" => serve_connections(incoming, signal, echo::stream_echo_conn).await,
            _ => Err(format!("unsupported stream mode: {mode}").into()),
        }
    };
    tokio::pin!(server);
    // Keep polling the process signal even after tonic exits its accept loop.
    tokio::select! {
        biased;
        _ = shutdown => {
            supervisor.deadline.send_replace(Some(Instant::now() + GRACE));
            stop.cancel();
            server.await
        }
        result = &mut server => result,
    }
}

pub(crate) async fn serve_connections<S, F>(
    mut incoming: impl futures_util::Stream<Item = std::io::Result<S>> + Unpin,
    shutdown: impl Future<Output = ()>,
    handler: impl Fn(S) -> F,
) -> BenchResult
where
    F: Future<Output = std::io::Result<()>> + Send + 'static,
{
    let mut handlers = JoinSet::new();
    tokio::pin!(shutdown);
    loop {
        tokio::select! {
            biased;
            _ = &mut shutdown => break,
            Some(done) = handlers.join_next(), if !handlers.is_empty() => done??,
            conn = incoming.next() => {
                let stream = conn.ok_or("RDMA listener stopped")??;
                handlers.spawn(handler(stream));
            }
        }
    }
    drop(incoming);
    while let Some(done) = handlers.join_next().await {
        done??;
    }
    Ok(())
}

pub async fn run_stream_server(
    opts: &ServerOpts,
    mode: &str,
    transport: &str,
    depth: usize,
    shutdown: impl Future<Output = ()>,
) -> BenchResult {
    if transport == "rsocket" {
        let driver_mode = opts.completion_mode.rsocket_mode()?;
        return with_rsocket(opts.connections, driver_mode, async |handle, supervisor| {
            let tls = (mode == "rh2")
                .then(|| bench_common::grpc::build_acceptor(&opts.cert, &opts.key))
                .transpose()?;
            let listener = handle.bind(opts.bind).await?;
            bench_common::lifecycle::ready("rsocket", listener.local_addr())?;
            let incoming = futures_util::stream::try_unfold(listener, |mut listener| async move {
                let (stream, _) = listener.accept().await?;
                Ok(Some((stream, listener)))
            });
            let stop = async {
                shutdown.await;
                supervisor
                    .deadline
                    .send_replace(Some(Instant::now() + GRACE));
            };
            if let Some(tls) = tls {
                serve_connections(Box::pin(incoming), stop, |stream| {
                    bench_common::grpc::serve(stream, tls.clone())
                })
                .await
            } else {
                serve_connections(Box::pin(incoming), stop, echo::stream_echo_conn).await
            }
        })
        .await;
    }
    let completion = opts.completion_mode.driver_mode(
        StreamRole::Acceptor,
        transport,
        opts.connections,
        depth,
    )?;
    with_driver(
        opts.bind,
        completion,
        opts.connections,
        async |handle, protocols| {
            let listener = Arc::new(handle.listen(opts.bind).await?);
            bench_common::lifecycle::ready("rdma", listener.local_addr())?;
            let supervisor = protocols.clone();
            match transport {
                "send-recv" => {
                    let config = send_recv_config(mode, depth, opts.payload)?;
                    let streams = RdmaIncoming::fail_fast(move || {
                        let l = listener.clone();
                        let protocols = protocols.clone();
                        async move {
                            let (stream, connection) = SendRecvStream::accept(&l, config).await?;
                            protocols.drive(stream.abort_handle(), connection)?;
                            Ok(stream)
                        }
                    });
                    serve(streams, opts, mode, shutdown, &supervisor).await
                }
                "read-ring" => {
                    let config = ReadRingConfig::default();
                    let streams = RdmaIncoming::fail_fast(move || {
                        let l = listener.clone();
                        let protocols = protocols.clone();
                        async move {
                            let (stream, connection) = ReadRingStream::accept(&l, config).await?;
                            protocols.drive(stream.abort_handle(), connection)?;
                            Ok(stream)
                        }
                    });
                    serve(streams, opts, mode, shutdown, &supervisor).await
                }
                "credit-ring" => {
                    let config = CreditRingConfig::default();
                    let streams = RdmaIncoming::fail_fast(move || {
                        let l = listener.clone();
                        let protocols = protocols.clone();
                        async move {
                            let (stream, connection) = CreditRingStream::accept(&l, config).await?;
                            protocols.drive(stream.abort_handle(), connection)?;
                            Ok(stream)
                        }
                    });
                    serve(streams, opts, mode, shutdown, &supervisor).await
                }
                "rrsocket" => {
                    let config = RrsocketConfig::default();
                    let drain = mode == "rh2";
                    let streams = RdmaIncoming::fail_fast(move || {
                        let l = listener.clone();
                        let protocols = protocols.clone();
                        async move {
                            let (stream, connection) = RrsocketStream::accept(&l, config).await?;
                            protocols.drive_rrsocket(stream.abort_handle(), connection, drain)?;
                            Ok(stream)
                        }
                    });
                    serve(streams, opts, mode, shutdown, &supervisor).await
                }
                _ => Err(format!("unsupported v3 transport: {transport}").into()),
            }
        },
    )
    .await?;
    match mode {
        "rh1" => eprintln!("rh1 server transport retired; TLS shutdown unobserved"),
        "rh2" => eprintln!("rh2 server transport retired; per-connection TLS outcomes unobserved"),
        _ => {}
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rsocket_requires_blocking_or_busy_streams() {
        let blocking = Some(PollMode::Blocking);
        validate("stream-echo", "rsocket", 4096, 0, blocking).unwrap();
        validate("rh2", "rsocket", 4096, 0, blocking).unwrap();
        assert!(validate("rh1", "rsocket", 4096, 0, blocking).is_err());
        assert!(validate("stream-echo", "rsocket", 4096, 0, Some(PollMode::SharedFd)).is_err());
        assert!(validate("stream-echo", "rsocket", 4096, 0, Some(PollMode::Fd)).is_err());
        assert!(validate("stream-echo", "rsocket", 4096, 43, blocking).is_err());
        assert!(validate("stream-echo", "read-ring", 4096, 43, blocking).is_err());
    }

    #[tokio::test]
    async fn rsocket_stops_driver_on_workload_timeout() {
        for mode in [RSocketDriverMode::Blocking, RSocketDriverMode::BusyPoll] {
            let error = with_rsocket::<()>(1, mode, async |_, supervisor| {
                supervisor.deadline.send_replace(Some(Instant::now()));
                std::future::pending().await
            })
            .await
            .unwrap_err();
            assert_eq!(error.to_string(), "rsocket benchmark deadline exceeded");
        }
    }

    #[test]
    fn busy_poll_supports_echo_and_grpc_only() {
        use PollMode::*;
        for transport in [
            "send-recv",
            "read-ring",
            "credit-ring",
            "rrsocket",
            "rsocket",
        ] {
            validate("stream-echo", transport, 4096, 0, Some(BusyPoll)).unwrap();
            validate("rh2", transport, 4096, 0, Some(BusyPoll)).unwrap();
            assert!(validate("rh1", transport, 4096, 0, Some(BusyPoll)).is_err());
        }
    }

    #[test]
    fn echo_pool_budget_scales_with_payload_without_changing_queue_depths() {
        let echo = send_recv_config("stream-echo", 512, 64).unwrap();
        let bytes = |pool: rdma_io::v3::PoolConfig| pool.buffer_count * pool.buffer_size;
        assert!((bytes(echo.send) + bytes(echo.recv)) * 256 < 25 * 1024 * 1024);
        let odd = send_recv_config("stream-echo", 4, 4093).unwrap();
        assert_eq!((odd.send.buffer_size, odd.recv.buffer_size), (4093, 4093));
        for (mode, payload) in [("rh1", 64), ("rh2", 64), ("stream-echo", 128 * 1024)] {
            let config = send_recv_config(mode, 512, payload).unwrap();
            assert_eq!(config.send.buffer_count, echo.send.buffer_count);
            assert_eq!(config.recv.buffer_count, echo.recv.buffer_count);
            assert_eq!(config.send.buffer_size, 64 * 1024);
            assert_eq!(config.recv.buffer_size, 64 * 1024);
        }
    }

    #[test]
    fn shared_fd_reserves_all_qp_slots() {
        for (role, transport, depth, send, recv) in [
            (StreamRole::Connector, "send-recv", 1, 8, 44),
            (StreamRole::Acceptor, "send-recv", 1, 8, 40),
            (StreamRole::Connector, "send-recv", 8, 36, 76),
            (StreamRole::Acceptor, "send-recv", 8, 36, 72),
            (StreamRole::Connector, "read-ring", 1, 176, 520),
            (StreamRole::Acceptor, "read-ring", 32, 176, 520),
            (StreamRole::Connector, "credit-ring", 1, 132, 268),
            (StreamRole::Acceptor, "credit-ring", 32, 132, 268),
            (StreamRole::Connector, "rrsocket", 1, 1536, 1552),
            (StreamRole::Acceptor, "rrsocket", 256, 1536, 1552),
        ] {
            assert_eq!(
                PollMode::SharedFd
                    .driver_mode(role, transport, 4, depth)
                    .unwrap(),
                CompletionMode::SharedFdSized(QueueDepths { send, recv })
            );
        }
    }

    #[test]
    fn busy_read_ring_reserves_the_token_and_fin() {
        let mode = |n| PollMode::BusyPoll.driver_mode(StreamRole::Connector, "read-ring", n, 256);
        assert_eq!(mode(7).unwrap(), CompletionMode::BusyPoll);
        assert!(mode(8).is_err());
    }

    #[test]
    fn reject_inapplicable_or_invalid_fd_budgets() {
        assert!(validate("echo", "tcp", 1500, 0, Some(PollMode::SharedFd)).is_err());
        for n in [0, i32::MAX as usize / 8 + 1, usize::MAX] {
            assert!(
                PollMode::SharedFd
                    .driver_mode(StreamRole::Connector, "send-recv", n, 1)
                    .is_err()
            );
        }
    }

    #[tokio::test]
    async fn expired_setup_timer_cannot_override_measurement_deadline() {
        use futures_util::FutureExt;

        let protocols = Protocols::new(1);
        let setup = Instant::now() + Duration::from_millis(20);
        protocols.deadline.send_replace(Some(setup));
        let mut expired = std::pin::pin!(protocols.expired());
        assert!(expired.as_mut().now_or_never().is_none());
        protocols
            .deadline
            .send_replace(Some(setup + Duration::from_secs(10)));
        tokio::time::sleep_until(setup + Duration::from_millis(5)).await;
        assert!(expired.as_mut().now_or_never().is_none());
        protocols.deadline.send_replace(Some(Instant::now()));
        tokio::time::timeout(Duration::from_secs(1), expired)
            .await
            .unwrap();
    }

    #[tokio::test]
    async fn stalled_rrsocket_drain_fails_supervision_from_the_release_timestamp() {
        let protocols = Protocols::new(1);
        let dropped = CancellationToken::new();
        let guard = dropped.clone().drop_guard();
        let stalled = async move {
            let _guard = guard;
            std::future::pending().await
        };
        let released = std::time::Instant::now() - GRACE;
        protocols
            .spawn(drain_rrsocket(stalled, async move { released }))
            .unwrap();
        tokio::time::timeout(Duration::from_secs(1), protocols.failed.cancelled())
            .await
            .unwrap();
        assert!(dropped.is_cancelled());
        assert!(protocols.deadline.borrow().is_none());
        let error = Protocols::finish(&mut protocols.stop()).await.unwrap_err();
        assert!(matches!(
            error.downcast_ref::<rdma_io::Error>(),
            Some(rdma_io::Error::Timeout(_))
        ));
    }

    #[tokio::test]
    async fn rrsocket_drain_accepts_only_timely_success_and_preserves_errors() {
        use std::future::{pending, ready};

        drain_rrsocket(ready(Ok(())), pending()).await.unwrap();
        let now = std::time::Instant::now();
        drain_rrsocket(ready(Ok(())), ready(now)).await.unwrap();
        assert!(matches!(
            drain_rrsocket(ready(Ok(())), ready(now - GRACE)).await,
            Err(rdma_io::Error::Timeout(_))
        ));
        let fault = rdma_io::Error::ConnectionFault("failed close");
        assert!(matches!(
            drain_rrsocket(ready(Err(fault)), ready(now - GRACE)).await,
            Err(rdma_io::Error::ConnectionFault("failed close"))
        ));
    }

    #[tokio::test]
    async fn supervision_bounds_live_slots_and_closes_admission() {
        let supervisor = Protocols::new(1);
        supervisor.spawn(std::future::pending()).unwrap();
        assert!(supervisor.spawn(async { Ok(()) }).is_err());
        assert!(supervisor.failed.is_cancelled());
        supervisor.stop().shutdown().await;

        let supervisor = Protocols::new(1);
        supervisor.spawn(async { Ok(()) }).unwrap();
        tokio::task::yield_now().await;
        supervisor.spawn(async { Ok(()) }).unwrap();
        Protocols::finish(&mut supervisor.stop()).await.unwrap();
        assert!(supervisor.spawn(async { Ok(()) }).is_err());
    }

    #[tokio::test]
    async fn server_shutdown_propagates_late_handler_errors() {
        use std::pin::Pin;
        use std::task::{Context, Poll};
        use tokio::io::DuplexStream;

        struct Incoming(Option<DuplexStream>);
        impl futures_util::Stream for Incoming {
            type Item = std::io::Result<DuplexStream>;
            fn poll_next(
                mut self: Pin<&mut Self>,
                _: &mut Context<'_>,
            ) -> Poll<Option<Self::Item>> {
                match self.0.take() {
                    Some(stream) => Poll::Ready(Some(Ok(stream))),
                    None => Poll::Pending,
                }
            }
        }
        impl tonic_tls::Incoming for Incoming {
            type Io = DuplexStream;
            type Error = std::io::Error;
        }

        let shutdown = CancellationToken::new();
        let (server, _client) = tokio::io::duplex(8);
        let result = serve_connections(Incoming(Some(server)), shutdown.cancelled(), |_| {
            shutdown.cancel();
            async {
                tokio::task::yield_now().await;
                Err(std::io::Error::other("late handshake failure"))
            }
        })
        .await;
        assert_eq!(result.unwrap_err().to_string(), "late handshake failure");
    }

    #[tokio::test]
    async fn protocol_panic_cancels_the_benchmark() {
        let protocols = Protocols::new(1);
        protocols
            .spawn(async { panic!("test ring failure") })
            .unwrap();
        tokio::time::timeout(Duration::from_secs(1), protocols.failed.cancelled())
            .await
            .unwrap();
        assert!(
            Protocols::finish(&mut protocols.stop())
                .await
                .unwrap_err()
                .is::<tokio::task::JoinError>()
        );
    }

    #[tokio::test]
    async fn late_protocol_failure_rejects_completed_measurement() {
        let protocols = Protocols::new(2);
        protocols.spawn(async { Ok(()) }).unwrap();
        protocols
            .spawn(async { Err(rdma_io::Error::ConnectionFault("late")) })
            .unwrap();
        let result = Protocols::finish(&mut protocols.stop()).await;
        assert!(protocols.failed.is_cancelled());
        assert!(matches!(
            result.unwrap_err().downcast_ref::<rdma_io::Error>(),
            Some(rdma_io::Error::ConnectionFault("late"))
        ));
    }

    #[test]
    fn reject_invalid_v3_ring_settings_before_listening() {
        let check = |transport, size, queue| validate("rh2", transport, size, queue, None);
        for (transport, depth) in [("read-ring", 43), ("credit-ring", 32)] {
            assert!(check(transport, 8192, depth).is_err());
            assert!(check(transport, 4096, 16).is_err());
            check(transport, 4096, 0).unwrap();
            check(transport, 4096, depth).unwrap();
        }
    }

    #[tokio::test]
    async fn accept_failure_ends_the_run_instead_of_retrying() {
        let fail = || async { Err(rdma_io::Error::ConnectionFault("test accept failure")) };
        let incoming = RdmaIncoming::<SendRecvStream>::fail_fast(fail);
        let err = serve_connections(incoming, std::future::pending(), echo::stream_echo_conn)
            .await
            .unwrap_err();
        assert!(err.to_string().contains("test accept failure"));
        let mut incoming = RdmaIncoming::<SendRecvStream>::fail_fast(fail);
        assert!(incoming.next().await.unwrap().is_err());
        assert!(incoming.next().await.is_none());
    }
}
