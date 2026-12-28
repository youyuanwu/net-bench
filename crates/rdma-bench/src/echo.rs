//! Fixed-size byte echo over v3 streams and a raw TCP baseline.

use std::collections::VecDeque;
use std::future::Future;
use std::net::SocketAddr;
use std::sync::Arc;
use std::time::{Duration, Instant};

use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::{Mutex, Semaphore};

use crate::common::BenchResult;
use crate::common::ClientOpts;
pub(crate) use bench_common::echo::stream_echo_conn;
use bench_common::echo::{EchoConfig, merge_connections, stream_client_conn};
use bench_common::load::{RateSchedule, per_conn_rate};
use bench_common::{ConnectionMeasurement, Measurement, RunMeasurement, spawn_resource_sampler};

const CONNECT_ATTEMPT_TIMEOUT: Duration = Duration::from_secs(30);

/// Log a failed connect attempt and back off, returning `true` if the caller
/// should retry. Transient CM setup failures (e.g. the MANA RoCEv2 preview's
/// intermittent "Unreachable"/"Rejected" or a hung handshake at high connection
/// counts) usually succeed on a later attempt, so a small bounded retry avoids
/// aborting the whole run on one flaky connection. Returns `false` once
/// `retries` is exhausted, signalling the caller to propagate the error. The
/// backoff grows linearly (200ms × attempt).
async fn backoff_or_giveup(
    what: &str,
    tries: u32,
    retries: u32,
    err: &dyn std::fmt::Display,
) -> bool {
    if tries >= retries {
        return false;
    }
    let backoff = Duration::from_millis(200 * (tries as u64 + 1));
    eprintln!(
        "{what} connect attempt {} failed ({err}); retrying in {}ms...",
        tries + 1,
        backoff.as_millis()
    );
    tokio::time::sleep(backoff).await;
    true
}

// ---------------------------------------------------------------------------
// Raw TCP echo baseline
// ---------------------------------------------------------------------------

/// TCP echo client for one connection, with `target` requests outstanding.
///
/// Uses a semaphore to bound outstanding requests and a shared FIFO of send
/// timestamps to match fixed-size responses back to requests. The server echoes
/// bytes verbatim, so each `payload`-sized read is exactly one response.
async fn tcp_client_conn(
    connection: usize,
    stream: TcpStream,
    payload: Arc<[u8]>,
    config: EchoConfig,
) -> Result<ConnectionMeasurement, tokio::task::JoinError> {
    if config.diagnostics {
        tcp_echo_loop::<true>(connection, stream, payload, config).await
    } else {
        tcp_echo_loop::<false>(connection, stream, payload, config).await
    }
}

async fn tcp_echo_loop<const DIAGNOSTICS: bool>(
    connection: usize,
    stream: TcpStream,
    payload: Arc<[u8]>,
    config: EchoConfig,
) -> Result<ConnectionMeasurement, tokio::task::JoinError> {
    let EchoConfig {
        depth: target,
        start: warmup_deadline,
        end: bench_deadline,
        rate: open_loop,
        ..
    } = config;
    let (mut rd, mut wr) = stream.into_split();
    let plen = payload.len();
    let sem = Arc::new(Semaphore::new(target));
    let times: Arc<Mutex<VecDeque<Instant>>> =
        Arc::new(Mutex::new(VecDeque::with_capacity(target + 2)));

    let sem_w = sem.clone();
    let times_w = times.clone();
    let mut sample = ConnectionMeasurement::echo::<DIAGNOSTICS>(connection);
    let writer = tokio::spawn(async move {
        let mut peak = 0;
        // Open-loop: pace at the per-connection rate and stamp each request with
        // its scheduled time; closed-loop: issue as fast as the permit allows and
        // stamp with the actual send time.
        let mut sched = open_loop.map(|rate| RateSchedule::new(rate, Instant::now()));
        while Instant::now() < bench_deadline {
            if let Some(s) = &sched {
                let next = s.next_scheduled();
                if Instant::now() < next {
                    let wake = tokio::time::Instant::from_std(next.min(bench_deadline));
                    tokio::time::sleep_until(wake).await;
                    if Instant::now() >= bench_deadline {
                        break;
                    }
                }
            }
            // Bound outstanding requests; a permit is returned by the reader.
            let permit = match sem_w.acquire().await {
                Ok(p) => p,
                Err(_) => break, // semaphore closed => stop
            };
            permit.forget();
            let stamp = match &mut sched {
                Some(s) => s.issue(),
                None => Instant::now(),
            };
            {
                let mut pending = times_w.lock().await;
                pending.push_back(stamp);
                if DIAGNOSTICS {
                    peak = peak.max(pending.len());
                }
            }
            if wr.write_all(&payload[..]).await.is_err() {
                return (true, peak);
            }
        }
        // Defer FIN until the reader drops its half. Otherwise a peer EOF
        // triggered by our own shutdown can race the reader's deadline.
        wr.forget();
        (false, peak)
    });

    let mut buf = vec![0u8; plen];
    let deadline = tokio::time::Instant::from_std(bench_deadline);
    loop {
        if Instant::now() >= bench_deadline {
            break;
        }
        match tokio::time::timeout_at(deadline, rd.read_exact(&mut buf)).await {
            Err(_elapsed) => break,
            Ok(Ok(_)) => {
                let done = Instant::now();
                let start = times.lock().await.pop_front();
                if let Some(start) = start {
                    if DIAGNOSTICS {
                        sample.observe_reply(done);
                    }
                    let in_window = if open_loop.is_some() {
                        done >= warmup_deadline
                    } else {
                        start >= warmup_deadline
                    };
                    if in_window {
                        sample.record_or_count_error(done.saturating_duration_since(start));
                    }
                }
                sem.add_permits(1);
            }
            Ok(Err(_)) => {
                sample.record_error();
                break;
            }
        }
    }

    // Stop the writer and collect any write failure.
    sem.close();
    let (failed, peak) = writer.await?;
    if DIAGNOSTICS {
        sample.observe_outstanding(peak);
    }
    if failed {
        sample.record_error();
    }
    Ok(sample)
}

/// Run the raw-TCP echo client (baseline for the RDMA transports).
pub async fn run_tcp_echo_client(
    opts: &ClientOpts,
    connect_retries: u32,
) -> Result<(), Box<dyn std::error::Error>> {
    let ClientOpts {
        connect: addr,
        connections,
        in_flight,
        payload,
        warmup,
        duration,
        threads,
        target_rps,
        ..
    } = *opts;
    let payload_buf: Arc<[u8]> = vec![b'x'; payload].into();

    let mut streams = Vec::with_capacity(connections);
    for _ in 0..connections {
        let mut tries = 0u32;
        let stream = loop {
            match tokio::time::timeout(CONNECT_ATTEMPT_TIMEOUT, TcpStream::connect(addr)).await {
                Ok(Ok(s)) => break s,
                Ok(Err(e)) => {
                    if !backoff_or_giveup("tcp", tries, connect_retries, &e).await {
                        return Err(e.into());
                    }
                }
                Err(_) => {
                    let e = format!("connect timed out after {CONNECT_ATTEMPT_TIMEOUT:?}");
                    if !backoff_or_giveup("tcp", tries, connect_retries, &e).await {
                        return Err(e.into());
                    }
                }
            }
            tries += 1;
        };
        stream.set_nodelay(true)?;
        streams.push(stream);
    }
    eprintln!(
        "Connected {connections} echo clients to {addr} \
         (mode=echo, transport=tcp, in_flight={in_flight}, threads={threads})"
    );

    let target = in_flight.max(1);
    let open_loop = per_conn_rate(target_rps, connections);
    let warmup_deadline = Instant::now() + Duration::from_secs(warmup);
    let bench_deadline = warmup_deadline + Duration::from_secs(duration);
    eprintln!("Warming up {warmup}s, then benchmarking {duration}s...");

    let sampler = spawn_resource_sampler(warmup_deadline, bench_deadline);

    let config = EchoConfig {
        depth: target,
        start: warmup_deadline,
        end: bench_deadline,
        rate: open_loop,
        diagnostics: opts.echo_diagnostics,
    };
    let mut handles = Vec::with_capacity(connections);
    for (id, stream) in streams.into_iter().enumerate() {
        handles.push(tokio::spawn(tcp_client_conn(
            id,
            stream,
            payload_buf.clone(),
            config,
        )));
    }

    let mut merged = RunMeasurement::new(connections);
    for handle in handles {
        merged.add(handle.await??)?;
    }

    let measurement = Measurement::from_run(merged, duration, payload, target_rps, sampler.await??);
    opts.result("echo", "tcp", target, measurement)
        .print(opts.report)?;
    Ok(())
}

/// Reads can split or coalesce writes; count only complete replies.
pub(crate) async fn run_stream_client<S, E>(
    connect: impl AsyncFn() -> Result<S, E>,
    opts: &ClientOpts,
    transport: &str,
    protocols: &crate::streams::Protocols,
) -> Result<BenchResult, Box<dyn std::error::Error>>
where
    S: AsyncRead + AsyncWrite + Unpin + Send + 'static,
    E: std::error::Error + 'static,
{
    if opts.payload == 0 || opts.in_flight == 0 || opts.connections == 0 {
        return Err("stream-echo requires nonzero payload, in-flight and connections".into());
    }
    let mut streams = Vec::with_capacity(opts.connections);
    for _ in 0..opts.connections {
        streams.push(connect().await?);
    }
    protocols.measuring(opts)?;
    let payload: Arc<[u8]> = vec![b'x'; opts.payload].into();
    let warmup = Instant::now() + Duration::from_secs(opts.warmup);
    let end = warmup + Duration::from_secs(opts.duration);
    let sampler = spawn_resource_sampler(warmup, end);
    let mut tasks = tokio::task::JoinSet::new();
    let config = EchoConfig {
        depth: opts.in_flight,
        start: warmup,
        end,
        rate: per_conn_rate(opts.target_rps, opts.connections),
        diagnostics: opts.echo_diagnostics,
    };
    let wait_for_eof = matches!(transport, "rrsocket" | "rsocket");
    for (id, mut stream) in streams.into_iter().enumerate() {
        let payload = payload.clone();
        tasks.spawn(async move {
            let sample = stream_client_conn(id, &mut stream, payload, config).await?;
            if wait_for_eof {
                // After SHUTDOWN, let the echo server send DISCONNECT before
                // dropping our reader would request a competing DISCONNECT.
                expect_echo_eof(&mut stream, end + Duration::from_secs(3)).await?;
            }
            Ok(sample)
        });
    }
    let merged = merge_connections(tasks).await?;
    let measurement = Measurement::from_run(
        merged,
        opts.duration,
        opts.payload,
        opts.target_rps,
        sampler.await??,
    );
    Ok(opts.result("stream-echo", transport, opts.in_flight, measurement))
}

async fn expect_echo_eof(
    stream: &mut (impl AsyncRead + Unpin),
    deadline: Instant,
) -> std::io::Result<()> {
    let mut byte = [0];
    if tokio::time::timeout_at(deadline.into(), stream.read(&mut byte)).await?? != 0 {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidData,
            "unexpected bytes after final echo reply",
        ));
    }
    Ok(())
}

#[tokio::test]
async fn echo_eof_requires_a_clean_peer_close_before_the_deadline() {
    use std::io::ErrorKind;

    let (mut client, mut server) = tokio::io::duplex(1);
    client.shutdown().await.unwrap();
    assert_eq!(
        expect_echo_eof(&mut client, Instant::now())
            .await
            .unwrap_err()
            .kind(),
        ErrorKind::TimedOut
    );
    server.write_u8(1).await.unwrap();
    server.shutdown().await.unwrap();
    let deadline = Instant::now() + Duration::from_secs(1);
    assert_eq!(
        expect_echo_eof(&mut client, deadline)
            .await
            .unwrap_err()
            .kind(),
        ErrorKind::InvalidData
    );
    expect_echo_eof(&mut client, deadline).await.unwrap();
}

#[tokio::test]
async fn paced_tcp_reader_can_finish_after_writer_deadline() {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let client = TcpStream::connect(listener.local_addr().unwrap())
        .await
        .unwrap();
    let (server, _) = listener.accept().await.unwrap();
    let echo = tokio::spawn(stream_echo_conn(server));
    let now = Instant::now();
    let conn = tcp_client_conn(
        0,
        client,
        vec![b'x'; 64].into(),
        EchoConfig {
            depth: 4,
            start: now,
            end: now + Duration::from_millis(200),
            rate: Some(1.0),
            diagnostics: true,
        },
    );
    tokio::pin!(conn);
    // Let the reader consume the only reply, then delay its next poll past
    // the deadline while the writer and server continue to run.
    tokio::select! {
        _ = &mut conn => panic!("connection finished before the deadline"),
        _ = tokio::time::sleep(Duration::from_millis(100)) => {}
    }
    tokio::time::sleep(Duration::from_millis(150)).await;
    let sample = conn.await.unwrap();
    assert_eq!(sample.completed(), 1);
    assert_eq!(sample.errors(), 0);
    echo.await.unwrap().unwrap();
}

#[tokio::test]
async fn stream_echo_pipelines_across_partial_reads_and_writes() {
    let (client, server) = tokio::io::duplex(11);
    let echo = tokio::spawn(stream_echo_conn(server));
    let now = Instant::now();
    let sample = stream_client_conn(
        0,
        client,
        vec![b'x'; 64].into(),
        EchoConfig {
            depth: 4,
            start: now,
            end: now + Duration::from_millis(200),
            rate: None,
            diagnostics: false,
        },
    )
    .await
    .unwrap();
    assert!(sample.completed() > 4);
    echo.await.unwrap().unwrap();
}

#[tokio::test]
async fn open_loop_paces_requests_not_fragments() {
    let (client, server) = tokio::io::duplex(11);
    let echo = tokio::spawn(stream_echo_conn(server));
    let now = Instant::now();
    let sample = stream_client_conn(
        0,
        client,
        vec![b'x'; 64].into(),
        EchoConfig {
            depth: 4,
            start: now,
            end: now + Duration::from_millis(150),
            rate: Some(1.0),
            diagnostics: false,
        },
    )
    .await
    .unwrap();
    assert_eq!(sample.completed(), 1);
    echo.await.unwrap().unwrap();
}

/// Run the raw-TCP echo server: accept until `shutdown` resolves, spawning a
/// byte-echo loop per connection.
pub async fn run_tcp_echo_server<S>(
    bind: SocketAddr,
    shutdown: S,
) -> Result<(), Box<dyn std::error::Error>>
where
    S: Future<Output = ()>,
{
    let listener = TcpListener::bind(bind).await?;
    bench_common::lifecycle::ready("tcp", listener.local_addr()?)?;

    tokio::pin!(shutdown);
    loop {
        tokio::select! {
            _ = &mut shutdown => break,
            res = listener.accept() => {
                match res {
                    Ok((stream, _)) => {
                        let _ = stream.set_nodelay(true);
                        tokio::spawn(async move {
                            if let Err(error) = stream_echo_conn(stream).await {
                                tracing::warn!(%error, "tcp echo connection failed");
                            }
                        });
                    }
                    Err(e) => tracing::warn!(error = %e, "tcp echo accept failed"),
                }
            }
        }
    }

    eprintln!("Echo server draining");
    Ok(())
}
