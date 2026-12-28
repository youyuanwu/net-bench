use super::diagnostics::{EchoConnection, EchoDiagnostics, EchoProbe};
use hdrhistogram::Histogram;
use std::io;
use std::time::{Duration, Instant};
use tokio::task::JoinSet;

fn histogram() -> Histogram<u64> {
    Histogram::new_with_bounds(1, 60_000_000, 3).expect("valid histogram bounds")
}

/// Owned by one task. Multiplexed RPC slots use the same connection index.
pub struct ConnectionMeasurement {
    connection: usize,
    latency: Histogram<u64>,
    errors: u64,
    echo: Option<EchoProbe>,
}

impl ConnectionMeasurement {
    pub fn new(connection: usize) -> Self {
        Self {
            connection,
            latency: histogram(),
            errors: 0,
            echo: None,
        }
    }

    pub fn echo<const DIAGNOSTICS: bool>(connection: usize) -> Self {
        let mut sample = Self::new(connection);
        if DIAGNOSTICS {
            sample.echo = Some(EchoProbe::new(Instant::now()));
        }
        sample
    }

    pub fn observe_outstanding(&mut self, depth: usize) {
        if let Some(probe) = &mut self.echo {
            probe.outstanding(depth);
        }
    }

    pub fn observe_reply(&mut self, now: Instant) {
        if let Some(probe) = &mut self.echo {
            probe.reply(now);
        }
    }

    pub fn completed(&self) -> u64 {
        self.latency.len()
    }

    pub fn record(&mut self, latency: Duration) -> io::Result<()> {
        self.latency
            .record(latency.as_micros() as u64)
            .map_err(io::Error::other)
    }

    pub fn record_or_count_error(&mut self, latency: Duration) {
        if self.record(latency).is_err() {
            self.record_error();
        }
    }

    pub fn record_error(&mut self) {
        self.errors += 1;
    }

    pub fn errors(&self) -> u64 {
        self.errors
    }
}

#[derive(Clone, Copy, Default)]
struct ConnectionTotals {
    completed: u64,
    errors: u64,
    echo: Option<EchoConnection>,
}

/// Keep small per-connection totals but release each task's histogram on merge.
pub struct RunMeasurement {
    pub(crate) latency: Histogram<u64>,
    connections: Vec<ConnectionTotals>,
}

impl RunMeasurement {
    pub fn new(connections: usize) -> Self {
        Self {
            latency: histogram(),
            connections: vec![ConnectionTotals::default(); connections],
        }
    }

    pub fn add(&mut self, sample: ConnectionMeasurement) -> io::Result<()> {
        let totals = self
            .connections
            .get_mut(sample.connection)
            .ok_or_else(|| io::Error::other("measurement connection index out of range"))?;
        self.latency
            .add(&sample.latency)
            .map_err(io::Error::other)?;
        totals.completed += sample.completed();
        totals.errors += sample.errors;
        if let Some(probe) = sample.echo {
            totals.echo = Some(probe.finish(totals.completed));
        }
        Ok(())
    }

    pub async fn collect(
        connections: usize,
        mut tasks: JoinSet<io::Result<ConnectionMeasurement>>,
    ) -> io::Result<Self> {
        let mut run = Self::new(connections);
        while let Some(done) = tasks.join_next().await {
            run.add(done??)?;
        }
        Ok(run)
    }

    pub(crate) fn merge_queue(&mut self, first: usize, queue: Self) -> io::Result<()> {
        let totals = self
            .connections
            .get_mut(first..first + queue.connections.len())
            .ok_or_else(|| io::Error::other("measurement queue range out of bounds"))?;
        self.latency.add(&queue.latency).map_err(io::Error::other)?;
        totals.copy_from_slice(&queue.connections);
        Ok(())
    }

    pub(crate) fn completed(&self) -> u64 {
        let count = self.connections.iter().map(|c| c.completed).sum();
        debug_assert_eq!(self.latency.len(), count);
        count
    }

    pub(crate) fn errors(&self) -> u64 {
        self.connections.iter().map(|c| c.errors).sum()
    }

    pub(crate) fn echo_diagnostics(&self) -> Option<EchoDiagnostics> {
        if self.connections.is_empty() {
            return None;
        }
        let connections = self
            .connections
            .iter()
            .map(|c| c.echo)
            .collect::<Option<Vec<_>>>()?;
        Some(EchoDiagnostics::new(connections))
    }
}

#[test]
fn multiplexed_slots_merge_by_connection_not_completion_order() -> io::Result<()> {
    let mut run = RunMeasurement::new(2);
    for (id, latency) in [(1, 40), (0, 10), (1, 100)] {
        let mut slot = ConnectionMeasurement::new(id);
        slot.record(Duration::from_micros(latency))?;
        if id == 0 {
            slot.record_error();
        }
        run.add(slot)?;
    }
    assert_eq!(run.connections[0].completed, 1);
    assert_eq!(run.connections[0].errors, 1);
    assert_eq!(run.connections[1].completed, 2);
    assert_eq!(run.connections[1].errors, 0);
    assert_eq!(run.latency.len(), 3);
    assert_eq!(run.latency.value_at_quantile(0.5), 40);
    let mut combined = RunMeasurement::new(3);
    combined.merge_queue(1, run)?;
    assert_eq!(combined.connections[1].errors, 1);
    assert_eq!(combined.connections[2].completed, 2);
    Ok(())
}
