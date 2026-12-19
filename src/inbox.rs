//! Carpeta de entrada opcional. La primera lectura establece la línea base.
//! No se eliminan ni se mueven archivos del usuario.
use crate::files;
use anyhow::{Result, ensure};
use std::{
    collections::BTreeMap,
    fs,
    path::{Path, PathBuf},
    sync::mpsc::{self, Receiver, Sender, TryRecvError},
    time::{Duration, SystemTime},
};

#[derive(Clone, PartialEq, Eq)]
struct Stamp(u64, SystemTime);
fn stamp(path: &Path) -> Result<Stamp> {
    let meta = fs::symlink_metadata(path)?;
    ensure!(meta.is_file(), "Ya no es un archivo normal");
    Ok(Stamp(meta.len(), meta.modified()?))
}
type Snapshot = BTreeMap<PathBuf, Stamp>;
fn scan(dir: &Path) -> Result<Snapshot> {
    let mut result = Snapshot::new();
    for item in fs::read_dir(dir)? {
        let item = item?;
        if !item.file_type()?.is_file() {
            continue;
        }
        let file = item.path();
        if files::supported(&file)
            && let Ok(s) = stamp(&file)
        {
            result.insert(file, s);
        }
    }
    Ok(result)
}
struct Tracker {
    previous: Snapshot,
    sent: Snapshot,
}
impl Tracker {
    fn new(initial: Snapshot) -> Self {
        Self {
            sent: initial.clone(),
            previous: initial,
        }
    }
    fn advance(&mut self, now: Snapshot) -> Vec<(PathBuf, Stamp)> {
        self.sent.retain(|p, _| now.contains_key(p));
        let mut ready = vec![];
        for (p, s) in &now {
            if s.0 > 0 && self.previous.get(p) == Some(s) && self.sent.get(p) != Some(s) {
                self.sent.insert(p.clone(), s.clone());
                ready.push((p.clone(), s.clone()));
            }
        }
        self.previous = now;
        ready
    }
}
pub struct Inbox {
    pub path: PathBuf,
    queue: Receiver<Result<(PathBuf, Stamp)>>,
    _stop: Sender<()>,
}
impl Inbox {
    pub fn start(path: PathBuf, library: &Path) -> Result<Self> {
        ensure!(
            !fs::canonicalize(&path)?.starts_with(fs::canonicalize(library)?),
            "Elija una carpeta fuera de la biblioteca interna"
        );
        let mut tracker = Tracker::new(scan(&path)?);
        let (tx, queue) = mpsc::sync_channel(100);
        let (stop, rx) = mpsc::channel();
        let dir = path.clone();
        std::thread::Builder::new()
            .name("entrada".into())
            .spawn(move || {
                while let Err(mpsc::RecvTimeoutError::Timeout) =
                    rx.recv_timeout(Duration::from_secs(2))
                {
                    match scan(&dir) {
                        Ok(snapshot) => {
                            for item in tracker.advance(snapshot) {
                                if tx.send(Ok(item)).is_err() {
                                    return;
                                }
                            }
                        }
                        Err(e) => {
                            let _ = tx.send(Err(e));
                            return;
                        }
                    }
                }
            })?;
        Ok(Self {
            path,
            queue,
            _stop: stop,
        })
    }
    pub fn next_file(&self) -> Result<Option<PathBuf>> {
        loop {
            match self.queue.try_recv() {
                Ok(entry) => {
                    let (path, seen) = entry?;
                    // Mientras el editor estaba ocupado pudo cambiar o desaparecer.
                    if stamp(&path).is_ok_and(|s| s == seen) {
                        return Ok(Some(path));
                    }
                }
                Err(TryRecvError::Empty) => return Ok(None),
                Err(TryRecvError::Disconnected) => {
                    anyhow::bail!("Se interrumpió la vigilancia de la carpeta")
                }
            }
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stable_only_once() -> Result<()> {
        let tmp = tempfile::tempdir()?;
        let folder = tmp.path();
        fs::write(folder.join("previo.png"), [1])?;
        let mut watch = Tracker::new(scan(folder)?);
        let path = folder.join("nuevo.TIF");
        fs::write(folder.join("ignorar.tmp"), [9])?;
        fs::write(&path, [])?;
        for _ in 0..2 {
            assert!(watch.advance(scan(folder)?).is_empty());
        }
        for n in 1..4 {
            fs::write(&path, vec![1; n])?;
            assert!(watch.advance(scan(folder)?).is_empty());
        }
        let batch = watch.advance(scan(folder)?);
        assert_eq!(batch.len(), 1);
        assert_eq!(batch[0].0, path);
        assert!(watch.advance(scan(folder)?).is_empty());
        fs::remove_file(&path)?;
        assert!(watch.advance(scan(folder)?).is_empty());
        fs::write(&path, [4])?;
        assert!(watch.advance(scan(folder)?).is_empty());
        assert_eq!(watch.advance(scan(folder)?).len(), 1);
        Ok(())
    }
    #[test]
    fn reject_internal_folder() -> Result<()> {
        let root = tempfile::tempdir()?;
        assert!(Inbox::start(root.path().into(), root.path()).is_err());
        Ok(())
    }
}
