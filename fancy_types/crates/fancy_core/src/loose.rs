//! A store in a directory, one file per object, as git keeps loose
//! objects: simple to look into, and a file per object. `pack` is the
//! default at rest; this is for when each object should be its own file.

use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

use crate::recipe::{Hash, Recipe};
use crate::store::{
    KeepIf, Meta, Object, Store, StoreError, check_object_hash, io_error, visible_names,
};

/// A store in a directory, one file per object:
/// `<root>/objects/<recipe>/<2 hex>/<62 hex>`, holding `kind ‖ 0 ‖ body`.
/// A file is written once, to a temporary name and renamed into place, and
/// checked against its hash whenever it's read.
pub struct DirStore {
    root: PathBuf,
}

/// Temporary files, numbered so two writers in a process never share one.
static TEMPORARY: AtomicU64 = AtomicU64::new(0);

impl DirStore {
    /// A store at a directory, made when the first object is put.
    pub fn new(root: impl Into<PathBuf>) -> DirStore {
        DirStore { root: root.into() }
    }

    pub fn root(&self) -> &Path {
        &self.root
    }

    fn path_of(&self, hash: &Hash) -> PathBuf {
        let hex = hex_of(&hash.bytes);
        self.root
            .join("objects")
            .join(hash.recipe.name())
            .join(&hex[..2])
            .join(&hex[2..])
    }
}

fn hex_of(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// Writes a file whole or not at all: to a temporary name beside it, then
/// renamed into place.
fn write_whole(path: &Path, bytes: &[u8]) -> Result<(), StoreError> {
    let dir = path.parent().expect("a file in a directory");
    fs::create_dir_all(dir).map_err(io_error(dir))?;
    let name = path.file_name().expect("a file name").to_string_lossy();
    let number = TEMPORARY.fetch_add(1, Ordering::Relaxed);
    let temporary = dir.join(format!(".{name}.{}.{number}.tmp", std::process::id()));
    let written = fs::File::create(&temporary)
        .and_then(|mut file| file.write_all(bytes))
        .map_err(io_error(&temporary))
        .and_then(|()| fs::rename(&temporary, path).map_err(io_error(path)));
    if written.is_err() {
        let _ = fs::remove_file(&temporary);
    }
    written
}

impl Store for DirStore {
    fn put_object(&self, hash: Hash, object: &Object) -> Result<(), StoreError> {
        let path = self.path_of(&hash);
        if path.exists() {
            return Ok(()); // same name, same content
        }
        write_whole(&path, &object.to_bytes())
    }

    fn get_object(&self, hash: &Hash) -> Result<Option<Object>, StoreError> {
        let path = self.path_of(hash);
        let bytes = match fs::read(&path) {
            Ok(bytes) => bytes,
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(io_error(&path)(error)),
        };
        let object = Object::of_bytes(&bytes).ok_or(StoreError::Corrupt(*hash))?;
        check_object_hash(hash, object).map(Some)
    }

    fn has_object(&self, hash: &Hash) -> Result<bool, StoreError> {
        Ok(self.path_of(hash).is_file())
    }

    fn hashes(&self) -> Result<Vec<Hash>, StoreError> {
        let mut found = Vec::new();
        for recipe in Recipe::ALL {
            let dir = self.root.join("objects").join(recipe.name());
            for (prefix, rest) in names_two_deep(&dir)? {
                if let Ok(hash) = format!("{recipe}:{prefix}{rest}").parse() {
                    found.push(hash);
                }
            }
        }
        Ok(found)
    }

    fn retain_objects(&self, keep: &KeepIf<'_>) -> Result<usize, StoreError> {
        let mut gone = Vec::new();
        for hash in self.hashes()? {
            if let Some(object) = self.get_object(&hash)?
                && !keep(&Meta::of_object(hash, &object))?
            {
                gone.push(hash);
            }
        }
        for hash in &gone {
            let path = self.path_of(hash);
            fs::remove_file(&path).map_err(io_error(&path))?;
        }
        Ok(gone.len())
    }
}

/// The (directory, file) names two levels down, skipping hidden ones (a
/// write under way). A directory that isn't there holds nothing.
fn names_two_deep(dir: &Path) -> Result<Vec<(String, String)>, StoreError> {
    let mut names = Vec::new();
    for outer in visible_names(dir)? {
        for inner in visible_names(&dir.join(&outer))? {
            names.push((outer.clone(), inner));
        }
    }
    Ok(names)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::recipe::BLOB;
    use crate::store::put_object;
    use crate::store::tests::{every_store_keeps_what_its_given, scratch};

    #[test]
    fn a_directory_store_keeps_what_its_given() {
        let root = scratch("dir");
        every_store_keeps_what_its_given(&DirStore::new(&root));
        let again = DirStore::new(&root);
        assert_eq!(again.hashes().unwrap().len(), 4, "it's all at rest");
        fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn a_directory_store_lays_out_like_git() {
        let root = scratch("layout");
        let store = DirStore::new(&root);
        let hash = put_object(&store, Recipe::Fb1, BLOB, b"x").unwrap();
        let hex = hex_of(&hash.bytes);
        let path = root.join("objects/fb1").join(&hex[..2]).join(&hex[2..]);
        assert_eq!(fs::read(&path).unwrap(), b"blob\0x");
        fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn a_directory_store_finds_a_damaged_file() {
        let root = scratch("damage");
        let store = DirStore::new(&root);
        let hash = put_object(&store, Recipe::Fb1, BLOB, b"good").unwrap();
        fs::write(store.path_of(&hash), b"blob\0evil").unwrap();
        assert_eq!(store.get_object(&hash), Err(StoreError::Corrupt(hash)));
        fs::write(store.path_of(&hash), b"no separator").unwrap();
        assert_eq!(store.get_object(&hash), Err(StoreError::Corrupt(hash)));
        fs::write(store.path_of(&hash), b"").unwrap();
        assert_eq!(store.get_object(&hash), Err(StoreError::Corrupt(hash)));
        // A stray file, and a write under way, aren't hashes.
        let dir = root.join("objects/fb1/00");
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("short"), b"").unwrap();
        fs::write(dir.join(".partial.tmp"), b"").unwrap();
        assert_eq!(store.hashes().unwrap(), vec![hash]);
        fs::remove_dir_all(root).unwrap();
    }
    #[test]
    #[ignore = "performance: scripts/test_performance runs it, in release"]
    fn many_objects_at_rest() {
        let root = scratch("many");
        let store = DirStore::new(&root);
        let start = std::time::Instant::now();
        let hashes: Vec<Hash> = (0..2000u32)
            .map(|i| put_object(&store, Recipe::Fb1, BLOB, &i.to_le_bytes()).unwrap())
            .collect();
        let put = start.elapsed();
        let start = std::time::Instant::now();
        for hash in &hashes {
            assert!(store.get_object(hash).unwrap().is_some());
        }
        let got = start.elapsed();
        assert_eq!(store.hashes().unwrap().len(), 2000);
        eprintln!("dir store, 2000 objects: put {put:?}, get {got:?}");
        fs::remove_dir_all(root).unwrap();
    }
}
