//! Store and Refs: where content and names live.
//!
//! Content is named by its hash and never changes, so a `Store` is four
//! calls: put, get, has, and the hashes held. Names that point at
//! hashes (a replica's head, the latest keyframe) are the only mutable
//! state, and `Refs` changes them by compare-and-swap.
//!
//! An object is a kind and a body. Kept as `kind ‖ 0 ‖ body`, with its
//! recipe in front it is exactly what its hash hashes, so any copy can be
//! checked. A change kept as an object (`put_change`) is named by its own
//! hash.
//!
//! Here: the trait, objects, and the memory store. The others:
//! `pack` (many objects to a file, the default at rest), `loose` (one
//! file per object, as git keeps loose ones), `compose` (stores over
//! stores: cached, layered, placed, kept), and `refs`.

use std::fmt;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, MutexGuard};

use crate::change::Change;
use crate::recipe::{
    self, ByHash, CHANGE, Hash, Kind, Recipe, RecipeError, canonical_json, serde_value_of_json,
};

// region: objects and errors

/// What a store keeps under a hash: a kind and a body.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Object {
    pub kind: String,
    pub body: Arc<[u8]>,
}

impl Object {
    pub fn new(kind: Kind, body: &[u8]) -> Object {
        Object {
            kind: kind.name().to_string(),
            body: body.into(),
        }
    }

    /// The object's size in bytes, as a store keeps it.
    pub fn size(&self) -> usize {
        self.kind.len() + 1 + self.body.len()
    }

    /// The hash this object has under a recipe.
    pub fn hash_under(&self, recipe: Recipe) -> Result<Hash, StoreError> {
        let kind = Kind::new(&self.kind)?;
        Ok(recipe::hash_of_body(recipe, kind, &self.body))
    }

    /// The object as one run of bytes: `kind ‖ 0 ‖ body`.
    pub fn to_bytes(&self) -> Vec<u8> {
        let mut bytes = Vec::with_capacity(self.size());
        bytes.extend_from_slice(self.kind.as_bytes());
        bytes.push(0);
        bytes.extend_from_slice(&self.body);
        bytes
    }

    /// Reads `kind ‖ 0 ‖ body`.
    pub fn of_bytes(bytes: &[u8]) -> Option<Object> {
        let split = bytes.iter().position(|&b| b == 0)?;
        let kind = std::str::from_utf8(&bytes[..split]).ok()?;
        Kind::new(kind).ok()?;
        Some(Object {
            kind: kind.to_string(),
            body: bytes[split + 1..].into(),
        })
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum StoreError {
    /// Reading or writing a file failed.
    Io { path: PathBuf, why: String },
    /// What a store holds under a hash doesn't hash to it.
    Corrupt(Hash),
    /// A body put under fj1 that isn't canonical JSON, a bad kind or hash.
    Recipe(RecipeError),
    /// A ref name that isn't one (see `RefName`).
    BadRefName(String),
    /// Another swap of this ref is under way, or one stopped part way (its
    /// lock file is still there).
    Locked(PathBuf),
    /// A store or function supplied by a user failed.
    User(String),
    /// Something another object names isn't in the store.
    Missing(Hash),
}

impl fmt::Display for StoreError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            StoreError::Io { path, why } => write!(f, "{}: {why}", path.display()),
            StoreError::Corrupt(hash) => write!(f, "what's held under {hash} isn't it"),
            StoreError::Recipe(error) => write!(f, "{error}"),
            StoreError::BadRefName(name) => write!(
                f,
                "a ref name is parts split by '/', each of letters, digits, '.', '_' \
                 or '-': none empty, none starting with '.' or ending in '.lock': {name:?}"
            ),
            StoreError::Locked(path) => write!(
                f,
                "{} is held: another swap is under way, or one stopped part way \
                 (remove the file if no other is running)",
                path.display()
            ),
            StoreError::User(why) => f.write_str(why),
            StoreError::Missing(hash) => write!(f, "the store has no {hash}"),
        }
    }
}

impl std::error::Error for StoreError {}

impl From<RecipeError> for StoreError {
    fn from(error: RecipeError) -> Self {
        StoreError::Recipe(error)
    }
}

pub(crate) fn io_error(path: &Path) -> impl FnOnce(io::Error) -> StoreError + '_ {
    move |error| StoreError::Io {
        path: path.to_path_buf(),
        why: error.to_string(),
    }
}

/// An object, if it hashes to the hash it was asked for by.
pub fn check_object_hash(hash: &Hash, object: Object) -> Result<Object, StoreError> {
    if object.hash_under(hash.recipe)? == *hash {
        Ok(object)
    } else {
        Err(StoreError::Corrupt(*hash))
    }
}

pub(crate) fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    // A panic while holding it leaves whole entries: the data is still good.
    mutex
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
}

// endregion

// region: Store

/// Content by hash. A store keeps what it's given and never changes it:
/// the same hash always names the same object.
pub trait Store: Send + Sync {
    /// Keeps an object under its hash, already checked (see `put_object`).
    /// Keeping one already held does nothing.
    fn put_object(&self, hash: Hash, object: &Object) -> Result<(), StoreError>;

    fn get_object(&self, hash: &Hash) -> Result<Option<Object>, StoreError>;

    fn has_object(&self, hash: &Hash) -> Result<bool, StoreError> {
        Ok(self.get_object(hash)?.is_some())
    }

    /// Every hash held, in no order.
    fn hashes(&self) -> Result<Vec<Hash>, StoreError>;

    /// Drops every object `keep` is false of, and says how many went: the
    /// one way anything leaves a store. A store that can't drop anything
    /// says so. `keep` mustn't use the store.
    fn retain_objects(&self, keep: &KeepIf<'_>) -> Result<usize, StoreError> {
        let _ = keep;
        Err(StoreError::User(
            "this store can't drop what it holds".into(),
        ))
    }
}

/// Whether an object stays, from what it is (see `Store::retain`).
pub type KeepIf<'a> = dyn Fn(&Meta) -> Result<bool, StoreError> + 'a;

pub type SharedStore = Arc<dyn Store>;

/// Puts a body of some kind under a recipe, and names it. Under fj1 the
/// body must be canonical JSON, so its hash is the value's.
pub fn put_object(
    store: &dyn Store,
    recipe: Recipe,
    kind: Kind,
    body: &[u8],
) -> Result<Hash, StoreError> {
    if recipe == Recipe::Fj1 {
        let text = std::str::from_utf8(body)
            .map_err(|e| RecipeError::BadJson(format!("not UTF-8: {e}")))?;
        if canonical_json(&serde_value_of_json(text)?) != body {
            return Err(RecipeError::BadJson("not in canonical form".into()).into());
        }
    }
    let hash = recipe::hash_of_body(recipe, kind, body);
    store.put_object(hash, &Object::new(kind, body))?;
    Ok(hash)
}

/// Puts a change, under its own hash.
pub fn put_change(store: &dyn Store, change: &Change) -> Result<Hash, StoreError> {
    store.put_object(change.hash(), &Object::new(CHANGE, &change.body()))?;
    Ok(change.hash())
}

/// The change a store holds under a hash, if any.
pub fn get_change(store: &dyn Store, hash: &Hash) -> Result<Option<Change>, StoreError> {
    let Some(object) = store.get_object(hash)? else {
        return Ok(None);
    };
    let change = (object.kind == CHANGE.name())
        .then(|| Change::of_body(&object.body))
        .flatten()
        .filter(|change| change.hash() == *hash);
    change.map(Some).ok_or(StoreError::Corrupt(*hash))
}

// endregion

// region: what placement sees

/// What a placement function sees of an object: its hash, kind and size,
/// and for a change its clock and replica. Whether it's final is the
/// function's to know (a horizon it holds, say).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Meta {
    pub hash: Hash,
    pub kind: String,
    pub size: usize,
    pub clock: Option<u64>,
    pub replica: Option<String>,
}

impl Meta {
    pub fn of_object(hash: Hash, object: &Object) -> Meta {
        let change = (object.kind == CHANGE.name())
            .then(|| Change::of_body(&object.body))
            .flatten();
        Meta {
            hash,
            kind: object.kind.clone(),
            size: object.size(),
            clock: change.as_ref().map(Change::clock),
            replica: change.map(|c| c.replica().to_string()),
        }
    }
}

// endregion

// region: in memory

/// A store in memory: what a log keeps when nothing else is given.
#[derive(Default)]
pub struct MemoryStore {
    objects: Mutex<ByHash<Object>>,
}

impl MemoryStore {
    pub fn new() -> MemoryStore {
        MemoryStore::default()
    }
}

impl Store for MemoryStore {
    fn put_object(&self, hash: Hash, object: &Object) -> Result<(), StoreError> {
        lock(&self.objects)
            .entry(hash)
            .or_insert_with(|| object.clone());
        Ok(())
    }

    fn get_object(&self, hash: &Hash) -> Result<Option<Object>, StoreError> {
        Ok(lock(&self.objects).get(hash).cloned())
    }

    fn has_object(&self, hash: &Hash) -> Result<bool, StoreError> {
        Ok(lock(&self.objects).contains_key(hash))
    }

    fn hashes(&self) -> Result<Vec<Hash>, StoreError> {
        Ok(lock(&self.objects).keys().copied().collect())
    }

    fn retain_objects(&self, keep: &KeepIf<'_>) -> Result<usize, StoreError> {
        let mut objects = lock(&self.objects);
        let mut gone = Vec::new();
        for (hash, object) in objects.iter() {
            if !keep(&Meta::of_object(*hash, object))? {
                gone.push(*hash);
            }
        }
        for hash in &gone {
            objects.remove(hash);
        }
        Ok(gone.len())
    }
}

// endregion

/// The names in a directory, skipping hidden ones (a write under way).
/// A directory that isn't there holds nothing.
pub(crate) fn visible_names(dir: &Path) -> Result<Vec<String>, StoreError> {
    let entries = match fs::read_dir(dir) {
        Ok(entries) => entries,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(error) => return Err(io_error(dir)(error)),
    };
    let mut names = Vec::new();
    for entry in entries {
        let name = entry.map_err(io_error(dir))?.file_name();
        let name = name.to_string_lossy();
        if !name.starts_with('.') {
            names.push(name.into_owned());
        }
    }
    Ok(names)
}

// endregion

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use crate::compose::{CachedStore, KeptStore, LayeredStore, PlacedStore};
    use crate::loose::DirStore;
    use crate::recipe::{BLOB, VALUE, hash_bytes};
    use std::sync::atomic::{AtomicU64, Ordering};

    /// A fresh directory under the system's temporary one.
    pub(crate) fn scratch(name: &str) -> PathBuf {
        static SCRATCH: AtomicU64 = AtomicU64::new(0);
        let dir = std::env::temp_dir().join(format!(
            "fancy_store_{name}_{}_{}",
            std::process::id(),
            SCRATCH.fetch_add(1, Ordering::Relaxed)
        ));
        let _ = fs::remove_dir_all(&dir);
        dir
    }

    pub(crate) fn every_store_keeps_what_its_given(store: &dyn Store) {
        assert!(store.hashes().unwrap().is_empty());
        let hash = put_object(store, Recipe::Fb1, BLOB, b"hello").unwrap();
        assert_eq!(hash, hash_bytes(BLOB, b"hello"));
        assert_eq!(
            put_object(store, Recipe::Fb1, BLOB, b"hello").unwrap(),
            hash
        );
        let empty = put_object(store, Recipe::Fb1, BLOB, b"").unwrap();
        let json = put_object(store, Recipe::Fj1, VALUE, br#"{"a":[1,2]}"#).unwrap();
        assert!(store.has_object(&hash).unwrap() && store.has_object(&empty).unwrap());
        assert_eq!(
            store.get_object(&hash).unwrap().unwrap().body.as_ref(),
            b"hello"
        );
        assert_eq!(store.get_object(&empty).unwrap().unwrap().body.len(), 0);
        assert_eq!(store.get_object(&json).unwrap().unwrap().kind, "value");
        let missing = hash_bytes(BLOB, b"never put");
        assert!(!store.has_object(&missing).unwrap());
        assert_eq!(store.get_object(&missing).unwrap(), None);
        let mut held = store.hashes().unwrap();
        held.sort();
        let mut want = vec![hash, empty, json];
        want.sort();
        assert_eq!(held, want);
        let change = Change::new(4, "r", b"\n\0payload", vec![hash]);
        assert_eq!(put_change(store, &change).unwrap(), change.hash());
        assert_eq!(get_change(store, &change.hash()).unwrap(), Some(change));
        assert_eq!(get_change(store, &missing).unwrap(), None);
        assert_eq!(
            get_change(store, &hash),
            Err(StoreError::Corrupt(hash)),
            "a blob isn't a change"
        );
    }
    pub(crate) fn every_store_drops_what_it_isnt_to_keep(store: &dyn Store) {
        every_store_keeps_what_its_given(store);
        let empty = hash_bytes(BLOB, b"");
        let change = |meta: &Meta| Ok(meta.kind == "change" || meta.hash == empty);
        assert_eq!(store.retain_objects(&change).unwrap(), 2);
        assert_eq!(store.hashes().unwrap().len(), 2);
        assert!(store.has_object(&empty).unwrap());
        assert!(!store.has_object(&hash_bytes(BLOB, b"hello")).unwrap());
        assert_eq!(store.get_object(&hash_bytes(BLOB, b"hello")).unwrap(), None);
        assert_eq!(store.retain_objects(&change).unwrap(), 0);
        let refused = store.retain_objects(&|_| Err(StoreError::User("no".into())));
        assert_eq!(refused, Err(StoreError::User("no".into())));
        assert_eq!(store.hashes().unwrap().len(), 2, "a refusal drops nothing");
    }
    #[test]
    fn every_store_drops_what_its_told_to() {
        every_store_drops_what_it_isnt_to_keep(&MemoryStore::new());
        let root = scratch("drop");
        every_store_drops_what_it_isnt_to_keep(&DirStore::new(&root));
        fs::remove_dir_all(&root).unwrap();
        every_store_drops_what_it_isnt_to_keep(&CachedStore::new(
            Arc::new(MemoryStore::new()),
            1 << 20,
        ));
        every_store_drops_what_it_isnt_to_keep(&LayeredStore::new(
            Arc::new(MemoryStore::new()),
            Arc::new(MemoryStore::new()),
        ));
        every_store_drops_what_it_isnt_to_keep(&PlacedStore::new(
            Box::new(|meta| Ok(usize::from(meta.size > 8))),
            vec![Arc::new(MemoryStore::new()), Arc::new(MemoryStore::new())],
        ));
        every_store_drops_what_it_isnt_to_keep(&KeptStore::new(
            Box::new(|_| Ok(true)),
            Arc::new(MemoryStore::new()),
        ));
    }
    #[test]
    fn a_store_that_cant_drop_says_so() {
        struct Forever(MemoryStore);
        impl Store for Forever {
            fn put_object(&self, hash: Hash, object: &Object) -> Result<(), StoreError> {
                self.0.put_object(hash, object)
            }
            fn get_object(&self, hash: &Hash) -> Result<Option<Object>, StoreError> {
                self.0.get_object(hash)
            }
            fn hashes(&self) -> Result<Vec<Hash>, StoreError> {
                self.0.hashes()
            }
        }
        let store = Forever(MemoryStore::new());
        assert!(matches!(
            store.retain_objects(&|_| Ok(true)),
            Err(StoreError::User(_))
        ));
    }
    #[test]
    fn a_memory_store_keeps_what_its_given() {
        every_store_keeps_what_its_given(&MemoryStore::new());
    }
    #[test]
    fn fj1_takes_only_canonical_json() {
        let store = MemoryStore::new();
        for bad in [&b"{\"b\":1, \"a\":2}"[..], b"nope", b"[1,]", b"\xff", b""] {
            assert!(matches!(
                put_object(&store, Recipe::Fj1, VALUE, bad),
                Err(StoreError::Recipe(_))
            ));
        }
        assert!(store.hashes().unwrap().is_empty());
    }
    #[test]
    fn objects_round_trip_as_bytes() {
        let object = Object::new(BLOB, b"a\0b");
        assert_eq!(Object::of_bytes(&object.to_bytes()), Some(object));
        assert_eq!(Object::of_bytes(b"\0body"), None, "an empty kind");
        assert_eq!(Object::of_bytes(b"nothing"), None);
    }
}
