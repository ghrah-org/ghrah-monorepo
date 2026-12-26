//! 仅诊断制品记录调用边界。测量结束后统一写盘。

#[cfg(feature = "timing")]
pub fn monotonic_ns() -> u64 {
    let mut now = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    // 与 Python 的 time.monotonic_ns() 使用同一个 Linux 单调时钟。
    unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut now) };
    now.tv_sec as u64 * 1_000_000_000 + now.tv_nsec as u64
}

#[cfg(feature = "timing")]
mod enabled {
    use std::{
        cell::RefCell,
        collections::HashMap,
        fs::File,
        io::{self, BufWriter, Write},
        path::PathBuf,
    };

    type Marks = HashMap<String, HashMap<String, u64>>;

    thread_local! {
        static PATH: Option<PathBuf> = std::env::var_os("LAB_TIMING_PATH").map(PathBuf::from);
        static MARKS: RefCell<Marks> = RefCell::new(HashMap::new());
    }

    pub fn mark(id: Option<&str>, phase: &str, when: u64) {
        if let Some(id) = id {
            MARKS.with_borrow_mut(|marks| {
                marks
                    .entry(id.into())
                    .or_default()
                    .insert(phase.to_owned(), when);
            });
        }
    }

    pub fn write() -> io::Result<()> {
        PATH.with(|path| {
            if let Some(path) = path {
                let mut file = BufWriter::new(File::create(path)?);
                MARKS.with_borrow(|marks| serde_json::to_writer(&mut file, marks))?;
                file.flush()?;
            }
            Ok(())
        })
    }
}

#[cfg(feature = "timing")]
pub use enabled::{mark, write};
#[cfg(feature = "timing")]
pub use monotonic_ns as stamp;

#[cfg(not(feature = "timing"))]
pub fn stamp() -> u64 {
    0
}

#[cfg(not(feature = "timing"))]
pub fn mark(_id: Option<&str>, _phase: &str, _when: u64) {}

pub fn here(id: Option<&str>, phase: &str) {
    if cfg!(feature = "timing") && id.is_some() {
        mark(id, phase, stamp());
    }
}
