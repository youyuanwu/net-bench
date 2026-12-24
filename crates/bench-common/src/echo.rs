//! Fixed-size byte echo shared by native and libfabric streams.

pub mod client;

use crate::histogram;
use crate::load::RateSchedule;
use hdrhistogram::Histogram;
use std::collections::VecDeque;
use std::io;
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};
use tokio::task::JoinSet;

pub async fn merge_connections(
    mut tasks: JoinSet<io::Result<Histogram<u64>>>,
) -> io::Result<Histogram<u64>> {
    let mut merged = histogram();
    while let Some(done) = tasks.join_next().await {
        let hist = done??;
        if hist.is_empty() {
            return Err(io::Error::other(
                "stream-echo connection completed no measured requests",
            ));
        }
        merged.add(&hist).map_err(io::Error::other)?;
    }
    Ok(merged)
}

pub async fn stream_client_conn(
    stream: impl AsyncRead + AsyncWrite + Unpin,
    payload: Arc<[u8]>,
    depth: usize,
    warmup: Instant,
    end: Instant,
    open_loop: Option<f64>,
) -> io::Result<Histogram<u64>> {
    let (mut rd, mut wr) = tokio::io::split(stream);
    let mut hist = histogram();
    let mut sent = VecDeque::with_capacity(depth);
    let mut reply = vec![0; payload.len()];
    let (mut written, mut read) = (0, 0);
    let mut schedule = open_loop.map(|rate| RateSchedule::new(rate, Instant::now()));
    let deadline = tokio::time::sleep_until((end + Duration::from_secs(3)).into());
    tokio::pin!(deadline);
    loop {
        let now = Instant::now();
        let measuring = now < end;
        if !measuring && sent.is_empty() {
            break;
        }
        // Pace only the first byte. Drain replies and finish partial requests
        // even after the measurement cutoff.
        let can_start = measuring && written == 0 && sent.len() < depth;
        let next = schedule.as_ref().map_or(now, RateSchedule::next_scheduled);
        tokio::select! {
            biased;
            _ = &mut deadline => return Err(io::ErrorKind::TimedOut.into()),
            _ = async { tokio::time::sleep_until(next.min(end).into()).await },
                if can_start && next > now => continue,
            n = wr.write(&payload[written..]), if written != 0 || (can_start && next <= now) => {
                let n = n?;
                if n == 0 {
                    return Err(io::ErrorKind::WriteZero.into());
                }
                if written == 0 {
                    sent.push_back(schedule.as_mut().map_or_else(Instant::now, RateSchedule::issue));
                }
                written += n;
                if written == payload.len() {
                    written = 0;
                }
            }
            n = rd.read(&mut reply[read..]), if !sent.is_empty() => {
                let n = n?;
                if n == 0 {
                    return Err(io::ErrorKind::UnexpectedEof.into());
                }
                read += n;
                if read == payload.len() {
                    let stamp = sent.pop_front().expect("outstanding request");
                    let now = Instant::now();
                    let in_window = if open_loop.is_some() { now >= warmup } else { stamp >= warmup };
                    if in_window && now < end {
                        hist.record(now.duration_since(stamp).as_micros() as u64).map_err(io::Error::other)?;
                    }
                    read = 0;
                }
            }
        }
    }
    tokio::time::timeout(Duration::from_secs(3), wr.shutdown()).await??;
    Ok(hist)
}

pub async fn stream_echo_conn(mut stream: impl AsyncRead + AsyncWrite + Unpin) -> io::Result<()> {
    let mut buf = vec![0u8; 64 * 1024];
    loop {
        let n = stream.read(&mut buf).await?;
        if n == 0 {
            return Ok(());
        }
        stream.write_all(&buf[..n]).await?;
    }
}

#[tokio::test]
async fn partial_io_counts_complete_requests_and_paces_only_new_ones() {
    for rate in [None, Some(1.0)] {
        let (client, server) = tokio::io::duplex(11);
        let echo = tokio::spawn(stream_echo_conn(server));
        let now = Instant::now();
        let hist = stream_client_conn(
            client,
            vec![b'x'; 64].into(),
            4,
            now,
            now + Duration::from_millis(150),
            rate,
        )
        .await
        .unwrap();
        if rate.is_some() {
            assert_eq!(hist.len(), 1);
        } else {
            assert!(hist.len() > 4);
        }
        echo.await.unwrap().unwrap();
    }
}
