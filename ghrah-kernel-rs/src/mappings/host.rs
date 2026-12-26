//! Linux 定长 memfd、独立文件描述租约和一次性描述符交接。
use super::super::wire::{Fault, Result, cb, keys};
use ciborium::Value;
use std::{
    fs::{File, OpenOptions},
    io::{self, Read},
    mem,
    os::{
        fd::{AsRawFd, FromRawFd},
        linux::net::SocketAddrExt,
        unix::net::{SocketAddr, UnixListener as StdListener},
    },
    time::Duration,
};
use tokio::{
    io::AsyncReadExt,
    net::{UnixListener, UnixStream},
    time::timeout,
};

fn fault(e: io::Error) -> Fault {
    Fault::new(match e.raw_os_error() {
        Some(libc::ENOMEM | libc::ENOSPC | libc::EMFILE | libc::ENFILE | libc::EFBIG) => {
            "MAPPING_RESOURCE_EXHAUSTED"
        }
        _ => "MAPPING_UNAVAILABLE",
    })
}

fn check(result: i32) -> Result<()> {
    if result == -1 {
        Err(fault(io::Error::last_os_error()))
    } else {
        Ok(())
    }
}

pub fn random<const N: usize>() -> Result<[u8; N]> {
    let mut bytes = [0; N];
    File::open("/dev/urandom")
        .and_then(|mut f| f.read_exact(&mut bytes))
        .map_err(fault)?;
    Ok(bytes)
}
pub fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

pub struct Lease(File);
impl Lease {
    pub fn new(size: u64) -> Result<Self> {
        // SAFETY: 名称以 NUL 结尾，成功时新描述符的唯一所有权交给 File。
        let raw = unsafe {
            libc::memfd_create(
                c"ghrah-map".as_ptr(),
                libc::MFD_CLOEXEC | libc::MFD_ALLOW_SEALING,
            )
        };
        check(raw)?;
        let file = unsafe { File::from_raw_fd(raw) };
        file.set_len(size).map_err(fault)?;
        check(unsafe {
            libc::fcntl(
                raw,
                libc::F_ADD_SEALS,
                libc::F_SEAL_SHRINK | libc::F_SEAL_GROW,
            )
        })?;
        Ok(Self(file))
    }
    pub fn freeze(&self) -> Result<()> {
        if !self.released() {
            return Err(Fault::new("MAPPING_UNAVAILABLE"));
        }
        check(unsafe {
            libc::fcntl(
                self.0.as_raw_fd(),
                libc::F_ADD_SEALS,
                libc::F_SEAL_WRITE | libc::F_SEAL_SEAL,
            )
        })
    }
    pub fn released(&self) -> bool {
        let fd = self.0.as_raw_fd();
        if unsafe { libc::flock(fd, libc::LOCK_EX | libc::LOCK_NB) } != 0 {
            return false;
        }
        unsafe { libc::flock(fd, libc::LOCK_UN) == 0 }
    }

    pub fn deliver(&self, stream: &UnixStream, write: bool, tracked: bool) -> Result<()> {
        // 内核保留创建时的描述，交付端单独打开。发送后立即释放本端副本。
        let file = OpenOptions::new()
            .read(true)
            .write(write || !tracked)
            .open(format!("/proc/self/fd/{}", self.0.as_raw_fd()))
            .map_err(fault)?;
        let fd = file.as_raw_fd();
        if tracked {
            check(unsafe { libc::flock(fd, libc::LOCK_EX | libc::LOCK_NB) })?;
        }
        let mut marker = *b"M";
        let mut iov = libc::iovec {
            iov_base: marker.as_mut_ptr().cast(),
            iov_len: 1,
        };
        let mut control = [0usize; 8];
        // SAFETY: 控制区按机器字对齐；iovec、控制头和唯一的 FD 在同步 sendmsg 返回前有效。
        unsafe {
            let mut msg: libc::msghdr = mem::zeroed();
            msg.msg_iov = &mut iov;
            msg.msg_iovlen = 1;
            msg.msg_control = control.as_mut_ptr().cast();
            let size = mem::size_of_val(&fd) as u32;
            msg.msg_controllen = libc::CMSG_SPACE(size) as usize;
            assert!(msg.msg_controllen <= mem::size_of_val(&control));
            let header = libc::CMSG_FIRSTHDR(&msg);
            (*header).cmsg_level = libc::SOL_SOCKET;
            (*header).cmsg_type = libc::SCM_RIGHTS;
            (*header).cmsg_len = libc::CMSG_LEN(size) as usize;
            libc::CMSG_DATA(header).cast::<i32>().write_unaligned(fd);
            if libc::sendmsg(stream.as_raw_fd(), &msg, libc::MSG_NOSIGNAL) != 1 {
                return Err(fault(io::Error::last_os_error()));
            }
        }
        Ok(())
    }
}

pub struct Offer {
    address: String,
    token: [u8; 32],
    listener: UnixListener,
}
impl Offer {
    pub fn new() -> Result<Self> {
        let address = format!("ghrah-map-{}", hex(&random::<16>()?));
        let addr = SocketAddr::from_abstract_name(&address).map_err(fault)?;
        let listener = StdListener::bind_addr(&addr).map_err(fault)?;
        listener.set_nonblocking(true).map_err(fault)?;
        Ok(Self {
            address,
            token: random()?,
            listener: UnixListener::from_std(listener).map_err(fault)?,
        })
    }
    pub fn metadata(&self) -> Value {
        cb(keys(&[
            ("address", cb(&self.address)),
            ("token", cb(hex(&self.token))),
            ("kernel_pid", cb(std::process::id())),
        ]))
    }
    pub async fn accept(self, pid: Option<u32>) -> Result<UnixStream> {
        timeout(Duration::from_secs(2), async {
            loop {
                let (mut stream, _) = self.listener.accept().await.map_err(fault)?;
                let peer = stream.peer_cred().map_err(fault)?;
                if peer.uid() != unsafe { libc::getuid() }
                    || pid.is_some_and(|id| peer.pid() != Some(id as i32))
                {
                    continue;
                }
                let mut presented = [0u8; 32];
                if matches!(
                    timeout(
                        Duration::from_millis(250),
                        stream.read_exact(&mut presented)
                    )
                    .await,
                    Ok(Ok(_))
                ) && presented == self.token
                {
                    return Ok(stream);
                }
            }
        })
        .await
        .map_err(|_| Fault::new("TIMED_OUT"))?
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::FileExt;

    #[test]
    fn aliases_delay_sealing_and_seals_reject_new_writers() {
        let lease = Lease::new(4096).unwrap();
        let path = format!("/proc/self/fd/{}", lease.0.as_raw_fd());
        let writer = OpenOptions::new()
            .read(true)
            .write(true)
            .open(&path)
            .unwrap();
        check(unsafe { libc::flock(writer.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) }).unwrap();
        writer.write_all_at(b"test", 0).unwrap();
        assert!(writer.set_len(4097).is_err());
        assert!(writer.set_len(4095).is_err());
        let alias = writer.try_clone().unwrap();
        drop(writer);
        assert!(!lease.released());
        assert_eq!(lease.freeze().unwrap_err().code, "MAPPING_UNAVAILABLE");
        drop(alias);
        lease.freeze().unwrap();
        assert!(lease.0.write_at(b"x", 0).is_err());
        let mut bytes = [0; 4];
        File::open(path).unwrap().read_exact(&mut bytes).unwrap();
        assert_eq!(&bytes, b"test");
    }
}
