use anyhow::{Result, ensure};
use std::net::Ipv4Addr;
use std::time::Duration;
use xdp_net::{WorkerContext, XdpApp, XdpMode, tcp::TcpOptions};

pub fn app(interface: String, ip: Ipv4Addr) -> Result<XdpApp> {
    let address = format!("{ip}/24")
        .parse()
        .map_err(|_| anyhow::anyhow!("invalid XDP address: {ip}"))?;
    Ok(XdpApp::new(interface, address).mode(XdpMode::Native))
}

pub fn options() -> TcpOptions {
    TcpOptions {
        buffer_size: 65536,
        ..TcpOptions::default()
    }
}

pub async fn drain(worker: &WorkerContext) -> Result<()> {
    // Returning from the last XdpApp callback aborts any remaining sockets.
    tokio::time::timeout(Duration::from_secs(12), async {
        while worker.reactor.socket_count() != 0 {
            tokio::time::sleep(Duration::from_millis(1)).await;
        }
    })
    .await?;
    ensure!(!worker.shutdown.is_requested(), "XDP worker interrupted");
    eprintln!(
        "XDP queue {} drained: {:?}",
        worker.queue_id,
        worker.reactor.statistics()
    );
    Ok(())
}
