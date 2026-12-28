//! Fixed-size byte echo shared by native and libfabric streams.

use crate::load::RateSchedule;
use crate::{ConnectionMeasurement, RunMeasurement};
use std::collections::VecDeque;
use std::io;
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};
use tokio::task::JoinSet;

pub async fn merge_connections(
    mut tasks: JoinSet<io::Result<ConnectionMeasurement>>,
) -> io::Result<RunMeasurement> {
    let mut merged = RunMeasurement::new(tasks.len());
    while let Some(done) = tasks.join_next().await {
        let sample = done??;
        if sample.completed() == 0 {
            return Err(io::Error::other(
                "stream-echo connection completed no measured requests",
            ));
        }
        merged.add(sample)?;
    }
    Ok(merged)
}

pub async fn stream_client_conn(
    connection: usize,
    stream: impl AsyncRead + AsyncWrite + Unpin,
    payload: Arc<[u8]>,
    depth: usize,
    warmup: Instant,
    end: Instant,
    open_loop: Option<f64>,
) -> io::Result<ConnectionMeasurement> {
    let (mut rd, mut wr) = tokio::io::split(stream);
    let mut sample = ConnectionMeasurement::new(connection);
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
                        sample.record(now.duration_since(stamp))?;
                    }
                    read = 0;
                }
            }
        }
    }
    tokio::time::timeout(Duration::from_secs(3), wr.shutdown()).await??;
    Ok(sample)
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
async fn one_idle_echo_connection_invalidates_the_whole_run() {
    let mut tasks = JoinSet::new();
    tasks.spawn(async {
        let mut sample = ConnectionMeasurement::new(0);
        sample.record(Duration::from_micros(20))?;
        Ok(sample)
    });
    tasks.spawn(async { Ok(ConnectionMeasurement::new(1)) });
    assert!(matches!(
        merge_connections(tasks).await,
        Err(e) if e.to_string().contains("no measured requests")
    ));
}

#[tokio::test]
async fn partial_io_counts_complete_requests_and_paces_only_new_ones() {
    for rate in [None, Some(1.0)] {
        let (client, server) = tokio::io::duplex(11);
        let echo = tokio::spawn(stream_echo_conn(server));
        let now = Instant::now();
        let sample = stream_client_conn(
            0,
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
            assert_eq!(sample.completed(), 1);
        } else {
            assert!(sample.completed() > 4);
        }
        echo.await.unwrap().unwrap();
    }
}
