use crate::Options;
use msquic::ffi;
use nix::sched::{CpuSet, sched_getaffinity, sched_setaffinity};
use nix::unistd::Pid;
use std::mem::{offset_of, size_of};
use tonic_h3::Error;
use tonic_h3::msquic::msquic_h3::{Registration, msquic};

// The native configuration ends with a variable-length array of processor IDs.
#[repr(C)]
struct ExecutionConfig {
    flags: ffi::QUIC_GLOBAL_EXECUTION_CONFIG_FLAGS,
    polling_idle_timeout_us: u32,
    processor_count: u32,
    processors: [u16; CpuSet::count()],
}

const HEADER: usize = offset_of!(ExecutionConfig, processors);
const _: () = assert!(HEADER == offset_of!(ffi::QUIC_GLOBAL_EXECUTION_CONFIG, ProcessorList));

fn mask(cpus: &[usize]) -> Result<CpuSet, Error> {
    let mut set = CpuSet::new();
    for &cpu in cpus {
        if set.is_set(cpu)? {
            return Err(format!("duplicate CPU {cpu}").into());
        }
        set.set(cpu)?;
    }
    Ok(set)
}

pub(super) fn configure(app: &[usize], quic: &[usize], budget: usize) -> Result<(), Error> {
    let app_mask = mask(app)?;
    let shared = app_mask == mask(quic)?;
    let assigned = if shared {
        app.len()
    } else {
        app.len() + quic.len()
    };
    if app.is_empty() || quic.is_empty() || assigned != budget {
        return Err(
            "MsQuic requires nonempty --app-cpus and --quic-cpus matching --threads".into(),
        );
    }
    let current = Pid::from_raw(0);
    let allowed = sched_getaffinity(current)?;
    for &cpu in app.iter().chain(quic) {
        if !allowed.is_set(cpu)? {
            return Err(format!("CPU {cpu} is outside the allowed CPU set").into());
        }
    }
    let mut config = ExecutionConfig {
        flags: ffi::QUIC_GLOBAL_EXECUTION_CONFIG_FLAGS_QUIC_GLOBAL_EXECUTION_CONFIG_FLAG_AFFINITIZE,
        polling_idle_timeout_us: 0,
        processor_count: quic.len().try_into()?,
        processors: [0; CpuSet::count()],
    };
    for (slot, &cpu) in config.processors.iter_mut().zip(quic) {
        if !shared && app_mask.is_set(cpu)? {
            return Err("MsQuic CPU sets must be identical or disjoint".into());
        }
        *slot = cpu.try_into()?;
    }
    // Initialize the API table before SetParam, but configure the pool before
    // the first registration triggers MsQuic's lazy datapath initialization.
    msquic::Api::get_ffi();
    let len = HEADER + quic.len() * size_of::<u16>();
    // SAFETY: a null handle selects a global parameter. The repr(C) buffer
    // contains the header and all advertised IDs; SetParam copies it synchronously.
    unsafe {
        msquic::Api::set_param(
            std::ptr::null_mut(),
            ffi::QUIC_PARAM_GLOBAL_EXECUTION_CONFIG,
            len.try_into()?,
            std::ptr::from_ref(&config).cast(),
        )?;
    }
    sched_setaffinity(current, &app_mask)?;
    if sched_getaffinity(current)? != app_mask {
        return Err("could not apply application CPU affinity".into());
    }
    Ok(())
}

impl Options {
    pub fn msquic_registration(&self) -> Result<Registration, Error> {
        let reg = Registration::new(&msquic::RegistrationConfig::default())?;
        let app = mask(&self.app_cpus)?;
        let mut pending = self
            .quic_cpus
            .iter()
            .map(|&cpu| Ok((cpu, mask(&[cpu])?)))
            .collect::<Result<Vec<_>, Error>>()?;
        for task in std::fs::read_dir("/proc/self/task")? {
            let tid = task?.file_name().to_string_lossy().parse()?;
            let actual = sched_getaffinity(Pid::from_raw(tid))?;
            // On one shared CPU the main thread has the native worker's mask too.
            if tid == std::process::id() as i32 && actual == app {
                continue;
            }
            if let Some(i) = pending.iter().position(|(_, expected)| *expected == actual) {
                pending.swap_remove(i);
            } else if actual != app {
                return Err(format!("unexpected MsQuic thread affinity for TID {tid}").into());
            }
        }
        if let Some((cpu, _)) = pending.first() {
            return Err(format!("missing MsQuic worker on CPU {cpu}").into());
        }
        eprintln!(
            "MsQuic CPUs: application={:?}, QUIC={:?}",
            self.app_cpus, self.quic_cpus
        );
        Ok(reg)
    }
}
