use crate::{BenchResult, Options, Result, Stream};
use bench_common::echo::{merge_connections, stream_client_conn};
use bench_common::load::per_conn_rate;
use bench_common::{Measurement, spawn_resource_sampler};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::io::{AsyncRead, AsyncWrite};
use tokio::task::JoinSet;

pub async fn measure(
    streams: Vec<Stream>,
    opts: &Options,
    warmup: u64,
    duration: u64,
    target_rps: Option<u64>,
) -> Result<BenchResult> {
    if streams.len() != opts.connections {
        return Err("stream count does not match requested connections".into());
    }
    let payload: Arc<[u8]> = vec![b'x'; opts.payload].into();
    let start = Instant::now() + Duration::from_secs(warmup);
    let end = start + Duration::from_secs(duration);
    let sampler = spawn_resource_sampler(start, end);
    let rate = per_conn_rate(target_rps, opts.connections);
    let mut tasks = JoinSet::new();
    for stream in streams {
        let payload = payload.clone();
        let depth = opts.in_flight;
        match stream {
            Stream::Local(io) => {
                tasks.spawn_local(stream_client_conn(io, payload, depth, start, end, rate))
            }
            Stream::Shared(io) => {
                tasks.spawn(stream_client_conn(io, payload, depth, start, end, rate))
            }
        };
    }
    let merged = merge_connections(tasks).await?;
    let measurement = Measurement::from_histogram(
        &merged,
        duration,
        opts.payload,
        0,
        target_rps,
        sampler.await??,
    );
    Ok(BenchResult::new(opts, measurement))
}

pub async fn stream_echo_conn(stream: impl AsyncRead + AsyncWrite + Unpin) -> Result {
    Ok(bench_common::echo::stream_echo_conn(stream).await?)
}
