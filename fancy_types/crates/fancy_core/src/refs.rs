//! Refs: names that point at hashes (a replica's head, the latest
//! keyframe), the only mutable state. They change by compare-and-swap.

use std::collections::BTreeMap;
use std::fmt;
use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use crate::recipe::Hash;
use crate::store::{StoreError, io_error, lock, visible_names};

/// A ref's name: parts split by '/', each of ASCII letters, digits, '.',
/// '_' and '-', none empty, none starting with '.' or ending in '.lock'
/// (so a name is always a safe relative path, and never a lock file).
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct RefName(String);

/// TODO say more about what this is and what is happening with it.
impl RefName {
    pub fn new(name: &str) -> Result<RefName, StoreError> {
        let part_ok = |part: &str| {
            !part.is_empty()
                && !part.starts_with('.')
                && !part.ends_with(".lock")
                && part
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
        };
        if name.split('/').all(part_ok) {
            Ok(RefName(name.to_string()))
        } else {
            Err(StoreError::BadRefName(name.to_string()))
        }
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl fmt::Display for RefName {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

/// Names that point at hashes: the only state that changes.
pub trait Refs: Send + Sync {
    fn read_ref(&self, name: &RefName) -> Result<Option<Hash>, StoreError>;

    /// Points a name at `new` (None removes it) if it points at `expected`
    /// now (None: if it isn't there). False, and nothing changed, if not.
    fn swap_ref(
        &self,
        name: &RefName,
        expected: Option<Hash>,
        new: Option<Hash>,
    ) -> Result<bool, StoreError>;

    /// Every name, sorted.
    fn list_names(&self) -> Result<Vec<RefName>, StoreError>;
}

pub type SharedRefs = Arc<dyn Refs>;

/// Refs in memory.
#[derive(Default)]
pub struct MemoryRefs {
    refs: Mutex<BTreeMap<RefName, Hash>>,
}

impl MemoryRefs {
    pub fn new() -> MemoryRefs {
        MemoryRefs::default()
    }
}

impl Refs for MemoryRefs {
    fn read_ref(&self, name: &RefName) -> Result<Option<Hash>, StoreError> {
        Ok(lock(&self.refs).get(name).copied())
    }

    fn swap_ref(
        &self,
        name: &RefName,
        expected: Option<Hash>,
        new: Option<Hash>,
    ) -> Result<bool, StoreError> {
        let mut refs = lock(&self.refs);
        if refs.get(name).copied() != expected {
            return Ok(false);
        }
        match new {
            Some(hash) => refs.insert(name.clone(), hash),
            None => refs.remove(name),
        };
        Ok(true)
    }

    fn list_names(&self) -> Result<Vec<RefName>, StoreError> {
        Ok(lock(&self.refs).keys().cloned().collect())
    }
}

/// Refs in a directory, as git keeps them: `<root>/refs/<name>` holds a
/// hash as text. A swap takes `<name>.lock` (made only if it isn't
/// there), checks the ref still points where expected, writes the lock and
/// renames it over the ref.
pub struct DirRefs {
    root: PathBuf,
}

impl DirRefs {
    pub fn new(root: impl Into<PathBuf>) -> DirRefs {
        DirRefs { root: root.into() }
    }

    fn path_of(&self, name: &RefName) -> PathBuf {
        self.root.join("refs").join(name.as_str())
    }
}

fn read_ref(path: &Path) -> Result<Option<Hash>, StoreError> {
    match fs::read_to_string(path) {
        Ok(text) => Ok(Some(text.trim_end().parse()?)),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(io_error(path)(error)),
    }
}

impl Refs for DirRefs {
    fn read_ref(&self, name: &RefName) -> Result<Option<Hash>, StoreError> {
        read_ref(&self.path_of(name))
    }

    fn swap_ref(
        &self,
        name: &RefName,
        expected: Option<Hash>,
        new: Option<Hash>,
    ) -> Result<bool, StoreError> {
        let path = self.path_of(name);
        let dir = path.parent().expect("refs/ is above it");
        fs::create_dir_all(dir).map_err(io_error(dir))?;
        let lock_path = path.with_file_name(format!(
            "{}.lock",
            path.file_name().expect("a name").to_string_lossy()
        ));
        let mut held = match fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&lock_path)
        {
            Ok(file) => file,
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {
                return Err(StoreError::Locked(lock_path));
            }
            Err(error) => return Err(io_error(&lock_path)(error)),
        };
        let swapped = (|| {
            if read_ref(&path)? != expected {
                return Ok(false);
            }
            match new {
                Some(hash) => {
                    held.write_all(format!("{hash}\n").as_bytes())
                        .map_err(io_error(&lock_path))?;
                    fs::rename(&lock_path, &path).map_err(io_error(&path))?;
                }
                None => match fs::remove_file(&path) {
                    Ok(()) => {}
                    Err(error) if error.kind() == io::ErrorKind::NotFound => {}
                    Err(error) => return Err(io_error(&path)(error)),
                },
            }
            Ok(true)
        })();
        // After a rename the lock is gone; otherwise let it go.
        let _ = fs::remove_file(&lock_path);
        swapped
    }

    fn list_names(&self) -> Result<Vec<RefName>, StoreError> {
        let mut names = Vec::new();
        let top = self.root.join("refs");
        let mut pending = vec![(top.clone(), String::new())];
        while let Some((dir, prefix)) = pending.pop() {
            for name in visible_names(&dir)? {
                if name.ends_with(".lock") {
                    continue;
                }
                let full = if prefix.is_empty() {
                    name.clone()
                } else {
                    format!("{prefix}/{name}")
                };
                if dir.join(&name).is_dir() {
                    pending.push((dir.join(&name), full));
                } else if let Ok(name) = RefName::new(&full) {
                    names.push(name);
                }
            }
        }
        names.sort();
        Ok(names)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::recipe::{BLOB, hash_bytes};
    use crate::store::tests::scratch;

    fn every_refs_swaps_by_what_it_expects(refs: &dyn Refs) {
        let head = RefName::new("heads/player-1").unwrap();
        let [a, b] = [b"a", b"b"].map(|x| hash_bytes(BLOB, x));
        assert_eq!(refs.read_ref(&head).unwrap(), None);
        assert!(
            !refs.swap_ref(&head, Some(a), Some(b)).unwrap(),
            "it isn't there"
        );
        assert!(refs.swap_ref(&head, None, Some(a)).unwrap());
        assert!(
            !refs.swap_ref(&head, None, Some(b)).unwrap(),
            "it is there now"
        );
        assert_eq!(refs.read_ref(&head).unwrap(), Some(a));
        assert!(refs.swap_ref(&head, Some(a), Some(b)).unwrap());
        assert_eq!(refs.read_ref(&head).unwrap(), Some(b));
        let other = RefName::new("keyframe").unwrap();
        assert!(refs.swap_ref(&other, None, Some(a)).unwrap());
        assert_eq!(
            refs.list_names().unwrap(),
            vec![head.clone(), other.clone()]
        );
        assert!(!refs.swap_ref(&head, Some(a), None).unwrap());
        assert!(refs.swap_ref(&head, Some(b), None).unwrap());
        assert_eq!(refs.read_ref(&head).unwrap(), None);
        assert_eq!(refs.list_names().unwrap(), vec![other]);
    }
    #[test]
    fn memory_refs_swap_by_what_they_expect() {
        every_refs_swaps_by_what_it_expects(&MemoryRefs::new());
    }
    #[test]
    fn directory_refs_swap_by_what_they_expect() {
        let root = scratch("refs");
        every_refs_swaps_by_what_it_expects(&DirRefs::new(&root));
        let refs = DirRefs::new(&root);
        let name = RefName::new("keyframe").unwrap();
        assert!(refs.read_ref(&name).unwrap().is_some(), "at rest");
        assert_eq!(
            fs::read_to_string(root.join("refs/keyframe")).unwrap(),
            format!("{}\n", hash_bytes(BLOB, b"a"))
        );
        fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn a_held_lock_stops_a_swap() {
        let root = scratch("lock");
        let refs = DirRefs::new(&root);
        let name = RefName::new("head").unwrap();
        fs::create_dir_all(root.join("refs")).unwrap();
        fs::write(root.join("refs/head.lock"), b"").unwrap();
        let a = hash_bytes(BLOB, b"a");
        assert!(matches!(
            refs.swap_ref(&name, None, Some(a)),
            Err(StoreError::Locked(_))
        ));
        assert_eq!(refs.read_ref(&name).unwrap(), None);
        assert!(refs.list_names().unwrap().is_empty(), "a lock isn't a ref");
        fs::remove_file(root.join("refs/head.lock")).unwrap();
        assert!(refs.swap_ref(&name, None, Some(a)).unwrap());
        fs::write(root.join("refs/head"), b"not a hash").unwrap();
        assert!(matches!(refs.read_ref(&name), Err(StoreError::Recipe(_))));
        fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn ref_names_are_safe_paths() {
        for good in ["head", "heads/player-1", "a.b_c-D9", "x/y/z"] {
            assert!(RefName::new(good).is_ok(), "{good}");
        }
        for bad in [
            "",
            "/head",
            "head/",
            "a//b",
            ".hidden",
            "a/../b",
            "..",
            "head.lock",
            "a b",
            "é",
            "a\\b",
            "a/.b",
        ] {
            assert!(RefName::new(bad).is_err(), "{bad:?}");
        }
    }
    #[test]
    fn swaps_race_and_one_wins() {
        let root = scratch("race");
        let refs = Arc::new(DirRefs::new(&root));
        let name = RefName::new("head").unwrap();
        let wins: usize = std::thread::scope(|scope| {
            let handles: Vec<_> = (0..8u8)
                .map(|i| {
                    let refs = refs.clone();
                    let name = name.clone();
                    scope.spawn(move || {
                        matches!(
                            refs.swap_ref(&name, None, Some(hash_bytes(BLOB, &[i]))),
                            Ok(true)
                        )
                    })
                })
                .collect();
            handles
                .into_iter()
                .map(|h| usize::from(h.join().unwrap()))
                .sum()
        });
        assert_eq!(wins, 1);
        fs::remove_dir_all(root).unwrap();
    }
}
