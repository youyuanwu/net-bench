use clap::Parser;
use libfabric_io_bench::{Options, Result, SETUP, drain, run, stream_echo_conn};
use std::net::SocketAddr;
use tokio::task::JoinSet;

#[derive(Parser)]
struct Args {
    #[command(flatten)]
    opts: Options,
    #[arg(long)]
    bind: SocketAddr,
    #[arg(long, default_value = "build/certs/key.pem")]
    key: std::path::PathBuf,
}

fn main() -> Result {
    let args = Args::parse();
    let opts = args.opts;
    opts.validate()?;
    let tls = (opts.mode == "rh2")
        .then(|| bench_common::grpc::build_acceptor(&opts.cert, &args.key))
        .transpose()?;
    run(&opts, async {
        let mut listener = opts.fabric(args.bind, true)?.listen()?;
        bench_common::lifecycle::ready("libfabric", listener.local_addr()?)?;
        let mut tasks = JoinSet::new();
        // Finish all blocking accepts before measurement.
        for _ in 0..opts.connections {
            let ep = if opts.fd() {
                listener.accept_fd(SETUP)?
            } else {
                listener.accept(SETUP)?
            };
            let stream = opts.start(ep, &mut tasks)?;
            if let Some(acceptor) = tls.clone() {
                tasks.spawn(async move { Ok(bench_common::grpc::serve(stream, acceptor).await?) });
            } else {
                tasks.spawn(stream_echo_conn(stream));
            }
        }
        drain(&mut tasks).await
    })?;
    bench_common::lifecycle::shutdown()?;
    Ok(())
}
