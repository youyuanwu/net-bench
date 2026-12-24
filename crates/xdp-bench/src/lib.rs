use anyhow::{Context, Result, ensure};
use nix::sched::{CpuSet, sched_getaffinity, sched_setaffinity};
use nix::unistd::Pid;
use serde::Deserialize;
use std::net::Ipv4Addr;
use std::process::Command;
use std::time::Duration;
use xdp_net::{
    ArpQueue, QueueStats, WorkerContext, XdpApp, XdpMode,
    tcp::{RssConfig, TcpOptions},
};

#[derive(clap::Args)]
pub struct DeviceArgs {
    #[arg(long)]
    interface: String,
    #[arg(long, default_value = "1", value_parser = clap::value_parser!(u32).range(1..))]
    pub queues: u32,
    /// Logical CPU IDs in RX queue order. Omit to leave placement to Linux.
    #[arg(long, value_delimiter = ',')]
    cores: Vec<usize>,
    /// Effective multi-queue MANA RSS readback from the endpoint supervisor.
    #[arg(long, value_parser = |s: &str| serde_json::from_str::<ManaRss>(s))]
    mana_rss: Option<ManaRss>,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
#[serde(rename_all = "kebab-case")]
struct ManaRss {
    ifname: String,
    rss_hash_key: Vec<u8>,
    rss_indirection_table: Vec<u32>,
    rss_hash_function: String,
    rss_input_transformation: std::collections::BTreeMap<String, bool>,
}

impl ManaRss {
    fn validate(&self, interface: &str, queues: u32) -> Result<()> {
        let transforms = &self.rss_input_transformation;
        let table = &self.rss_indirection_table;
        ensure!(
            self.ifname == interface
                && self.rss_hash_function == "toeplitz"
                && self.rss_hash_key.len() == 40
                && queues > 1
                && table.len().is_power_of_two()
                && (queues as usize..=65536).contains(&table.len())
                && table
                    .iter()
                    .enumerate()
                    .all(|(i, &q)| q == i as u32 % queues)
                && transforms.get("symmetric-xor") == Some(&false)
                && transforms.get("symmetric-or-xor") == Some(&false)
                && !transforms.values().any(|&enabled| enabled),
            "expected round-robin MANA Toeplitz RSS over {queues} queues on {interface}"
        );
        Ok(())
    }
}

impl DeviceArgs {
    pub fn app(&self, ip: Ipv4Addr) -> Result<XdpApp> {
        ensure!(
            self.cores.is_empty()
                || (self.cores.len() == self.queues as usize
                    && self
                        .cores
                        .iter()
                        .enumerate()
                        .all(|(i, cpu)| !self.cores[..i].contains(cpu))),
            "--cores requires one distinct CPU per queue"
        );
        ensure!(
            self.mana_rss.is_some() == (self.queues > 1),
            "--mana-rss is required only for multi-queue XDP"
        );
        if let Some(rss) = &self.mana_rss {
            rss.validate(&self.interface, self.queues)?;
        }
        let address = format!("{ip}/24")
            .parse()
            .map_err(|_| anyhow::anyhow!("invalid XDP address: {ip}"))?;
        Ok(XdpApp::new(&self.interface, address)
            .queues(0..self.queues)
            .arp_queue(ArpQueue::First)
            .mode(XdpMode::Native)
            .descriptors(256, 256)
            .frames_per_queue(512, 512))
    }

    pub fn client_app(&self, ip: Ipv4Addr) -> Result<XdpApp> {
        let mut app = self.app(ip)?;
        if let Some(rss) = &self.mana_rss {
            // Linux MANA cannot report TCP hash fields. The full reverse tuple
            // was independently verified on the two-channel VF, not on NetVSC.
            let policy = RssConfig::from_verified_parameters(
                rss.rss_hash_key.clone(),
                rss.rss_indirection_table.clone(),
            )?;
            app = app.tcp_active_open_rss(policy);
        }
        Ok(app)
    }

    pub fn prepare_worker(&self, queue: u32) -> Result<()> {
        // Native attachment can reset RSS. XdpApp starts callbacks only after
        // every queue has bound, so check before accepting or opening a flow.
        if let Some(expected) = &self.mana_rss {
            let output = Command::new("/usr/sbin/ethtool")
                .args(["-j", "-x", &self.interface])
                .output()
                .context("read MANA RSS after XDP attachment")?;
            ensure!(
                output.status.success(),
                "ethtool RSS query failed: {}",
                String::from_utf8_lossy(&output.stderr)
            );
            let [current]: [ManaRss; 1] = serde_json::from_slice(&output.stdout)?;
            ensure!(
                &current == expected,
                "MANA RSS changed after XDP attachment"
            );
        }
        if !self.cores.is_empty() {
            let cpu = self.cores[queue as usize];
            let thread = Pid::from_raw(0);
            let mut mask = CpuSet::new();
            mask.set(cpu)?;
            ensure!(
                sched_getaffinity(thread)?.is_set(cpu)?,
                "CPU {cpu} unavailable"
            );
            sched_setaffinity(thread, &mask)?;
            ensure!(
                sched_getaffinity(thread)? == mask,
                "failed to pin queue {queue} to CPU {cpu}"
            );
            eprintln!("XDP affinity: queue_id={queue} cpu={cpu}");
        }
        Ok(())
    }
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

#[cfg(test)]
mod tests {
    use super::*;

    fn device() -> DeviceArgs {
        DeviceArgs {
            interface: "ens1d1".into(),
            queues: 2,
            cores: vec![1, 0],
            mana_rss: Some(ManaRss {
                ifname: "ens1d1".into(),
                rss_hash_key: (0..40).collect(),
                rss_indirection_table: [0, 1].repeat(32),
                rss_hash_function: "toeplitz".into(),
                rss_input_transformation: [
                    ("symmetric-xor".into(), false),
                    ("symmetric-or-xor".into(), false),
                ]
                .into(),
            }),
        }
    }

    #[test]
    fn multi_queue_requires_the_matching_vf_and_ordered_rss() {
        let ip = Ipv4Addr::new(192, 0, 2, 1);
        let mut args = device();
        args.client_app(ip).unwrap();
        args.mana_rss
            .as_mut()
            .unwrap()
            .rss_indirection_table
            .swap(0, 1);
        assert!(args.client_app(ip).is_err());
        let mut args = device();
        args.interface = "eth0".into();
        assert!(args.app(ip).is_err());
        args.mana_rss = None;
        assert!(args.client_app(ip).is_err());
        args.queues = 1;
        args.cores.clear();
        args.client_app(ip).unwrap();
    }

    #[test]
    fn rss_uses_the_effective_queue_count_and_table_length() {
        let ip = Ipv4Addr::new(192, 0, 2, 1);
        let mut args = device();
        args.cores.clear();
        for (queues, size) in [(3, 64), (4, 128), (8, 64)] {
            args.queues = queues;
            args.mana_rss.as_mut().unwrap().rss_indirection_table =
                (0..queues).cycle().take(size).collect();
            args.client_app(ip).unwrap();
            args.mana_rss.as_mut().unwrap().rss_indirection_table.pop();
            assert!(args.client_app(ip).is_err());
        }
        args.mana_rss.as_mut().unwrap().rss_indirection_table = (0..4).collect();
        assert!(args.client_app(ip).is_err());
    }

    #[test]
    fn reject_incomplete_or_duplicate_worker_placements_before_binding() {
        let mut args = device();
        for cores in [vec![0], vec![1, 1]] {
            args.cores = cores;
            assert!(args.app(Ipv4Addr::new(192, 0, 2, 1)).is_err());
        }
    }
}
