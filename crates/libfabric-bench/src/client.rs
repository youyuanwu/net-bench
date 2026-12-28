use bench_common::{ClientArgs, grpc};
use clap::Parser;
use libfabric_io_bench::{DRAIN, Options, Result, SETUP, Stream, drain, measure, run};
use std::net::SocketAddr;
use std::num::NonZeroU64;
use std::time::Duration;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::task::JoinSet;
use tokio::time::timeout;

#[derive(Parser)]
struct Args {
    #[command(flatten)]
    opts: Options,
    #[arg(long)]
    connect: SocketAddr,
    #[arg(long, default_value_t = 2)]
    warmup: u64,
    #[arg(long, default_value_t = 5, value_parser = clap::value_parser!(u64).range(1..))]
    duration: u64,
    #[command(flatten)]
    client: ClientArgs,
}

enum Workload {
    Echo(Vec<Stream>),
    Grpc(grpc::Channels),
}

async fn preflight(stream: &mut (impl AsyncReadExt + AsyncWriteExt + Unpin)) -> Result {
    stream.write_all(b"x").await?;
    if stream.read_u8().await? != b'x' {
        return Err("invalid preflight echo".into());
    }
    Ok(())
}

fn main() -> Result {
    let args = Args::parse();
    let opts = args.opts;
    opts.validate()?;
    args.client.validate_workload(opts.mode == "stream-echo")?;
    let target_rps = args.client.target_rps.map(NonZeroU64::get);
    let limit = Duration::from_secs(args.warmup)
        .checked_add(Duration::from_secs(args.duration))
        .and_then(|d| d.checked_add(DRAIN))
        .and_then(|d| tokio::time::Instant::now().checked_add(d).map(|_| d))
        .ok_or("benchmark deadline overflow")?;
    run(&opts, async {
        let fabric = opts.fabric(args.connect, false)?;
        let mut drivers = JoinSet::new();
        let mut streams = Vec::with_capacity(opts.connections);
        for _ in 0..opts.connections {
            streams.push(opts.connect(&fabric, &mut drivers)?);
        }

        // Establish the full cohort before TLS: the server accepts synchronously.
        let ready = if opts.mode == "rh2" {
            let budget = SETUP + Duration::from_secs(opts.connections as u64);
            Workload::Grpc(
                timeout(budget, grpc::channels(streams, args.connect, &opts.cert)).await??,
            )
        } else {
            // Finish ring setup before starting the clock, even without warmup.
            timeout(SETUP, async {
                for stream in &mut streams {
                    preflight(stream).await?;
                }
                Result::Ok(())
            })
            .await??;
            Workload::Echo(streams)
        };
        let workload = async {
            match ready {
                Workload::Grpc(clients) => {
                    let measurement = clients
                        .measure(
                            opts.payload,
                            opts.in_flight,
                            args.warmup,
                            args.duration,
                            target_rps,
                        )
                        .await?;
                    Ok(opts.report(measurement))
                }
                Workload::Echo(streams) => {
                    measure(
                        streams,
                        &opts,
                        args.warmup,
                        args.duration,
                        target_rps,
                        args.client.echo_diagnostics,
                    )
                    .await
                }
            }
        };
        let (report, ()) = timeout(limit, async {
            tokio::try_join!(workload, drain(&mut drivers))
        })
        .await??;
        report.print(args.client.report)?;
        Ok(())
    })
}
