use anyhow::{Result, ensure};
use std::net::Ipv4Addr;
use std::time::Duration;
use xdp_net::{QueueStats, WorkerContext, XdpApp, XdpMode, tcp::TcpOptions};

pub fn app(interface: String, ip: Ipv4Addr) -> Result<XdpApp> {
    let address = format!("{ip}/24")
        .parse()
        .map_err(|_| anyhow::anyhow!("invalid XDP address: {ip}"))?;
    Ok(XdpApp::new(interface, address)
        .mode(XdpMode::Native)
        .descriptors(256, 256)
        .frames_per_queue(512, 512))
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
    Ok(())
}

pub fn log_stats(queues: &[QueueStats]) {
    for queue in queues {
        let kernel = queue.kernel;
        eprintln!(
            "XDP queue {} drained: {:?} {:?} rx_dropped={} rx_ring_full={} rx_fill_ring_empty_descs={} rx_invalid_descs={} tx_invalid_descs={}",
            queue.queue_id,
            queue.config,
            queue.reactor,
            kernel.rx_dropped(),
            kernel.rx_ring_full(),
            kernel.rx_fill_ring_empty_descs(),
            kernel.rx_invalid_descs(),
            kernel.tx_invalid_descs()
        );
    }
}
