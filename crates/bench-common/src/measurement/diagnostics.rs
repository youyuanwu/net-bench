use serde::Serialize;
use std::time::{Duration, Instant};

#[derive(Clone, Copy, Default, Serialize)]
pub struct EchoConnection {
    pub completed: u64,
    pub peak_outstanding: usize,
    pub max_reply_gap_us: u64,
    pub gaps_100ms: u64,
}

pub(super) struct EchoProbe {
    last_reply: Instant,
    stats: EchoConnection,
}

impl EchoProbe {
    pub(super) fn new(start: Instant) -> Self {
        Self {
            last_reply: start,
            stats: EchoConnection::default(),
        }
    }

    pub(super) fn outstanding(&mut self, depth: usize) {
        self.stats.peak_outstanding = self.stats.peak_outstanding.max(depth);
    }

    pub(super) fn reply(&mut self, now: Instant) {
        let gap = now.duration_since(self.last_reply);
        self.last_reply = now;
        self.stats.max_reply_gap_us = self.stats.max_reply_gap_us.max(gap.as_micros() as u64);
        self.stats.gaps_100ms += u64::from(gap >= Duration::from_millis(100));
    }

    pub(super) fn finish(self, completed: u64) -> EchoConnection {
        EchoConnection {
            completed,
            ..self.stats
        }
    }
}

#[derive(Serialize)]
pub struct EchoDiagnostics {
    pub connections: Vec<EchoConnection>,
    pub jain_fairness: Option<f64>,
}

impl EchoDiagnostics {
    pub(super) fn new(connections: Vec<EchoConnection>) -> Self {
        let total: f64 = connections.iter().map(|c| c.completed as f64).sum();
        let squares: f64 = connections
            .iter()
            .map(|c| (c.completed as f64).powi(2))
            .sum();
        let jain_fairness = if total > 0.0 {
            Some(total * total / (connections.len() as f64 * squares))
        } else {
            None
        };
        Self {
            connections,
            jain_fairness,
        }
    }

    pub(super) fn print_text(&self) {
        if let Some(fairness) = self.jain_fairness {
            println!("Echo fairness (Jain): {fairness:.6}");
        }
        for (id, c) in self.connections.iter().enumerate() {
            println!(
                "Echo connection {id}: {} measured, peak depth {}, max gap {} us, {} gaps >= 100 ms",
                c.completed, c.peak_outstanding, c.max_reply_gap_us, c.gaps_100ms
            );
        }
    }
}

#[test]
fn gaps_include_first_and_unmeasured_replies_at_the_threshold() {
    let start = Instant::now();
    let mut probe = EchoProbe::new(start);
    for us in [100_000, 199_999, 349_999] {
        probe.reply(start + Duration::from_micros(us));
    }
    let stats = probe.finish(1);
    assert_eq!(stats.gaps_100ms, 2);
    assert_eq!(stats.max_reply_gap_us, 150_000);
    assert_eq!(stats.completed, 1);
}
