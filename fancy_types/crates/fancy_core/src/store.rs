//! Store and Refs: where content and names live.
//!
//! Content is named by its digest and never changes, so a `Store` is four
//! calls: put, get, has, and the digests held. Names that point at
//! digests (a replica's head, the latest keyframe) are the only mutable
//! state, and `Refs` changes them by compare-and-swap.
//!
//! An object is a kind and a body. Kept as `kind ‖ 0 ‖ body`, with its
//! recipe in front it is exactly what its digest hashes, so any copy can be
//! checked. A change kept as an object (`put_change`) is named by its own
//! digest.
//!
//! The defaults are a memory store and a directory laid out like git's.
//! The rest is composed: `Cached` (a hydration cache bounded by bytes),
//! `Layered`, `Placed` and `Kept`, each a store over stores.

use std::collections::BTreeMap;
use std::fmt;
use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};

use crate::change::Change;
use crate::recipe::{
    self, CHANGE, Digest, DigestMap, DigestSet, Kind, Recipe, RecipeError, canonical_json,
    value_of_json,
};

// region: objects and errors

/// What a store keeps under a digest: a kind and a body.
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

    /// The digest this object has under a recipe.
    pub fn digest_under(&self, recipe: Recipe) -> Result<Digest, StoreError> {
        let kind = Kind::new(&self.kind)?;
        Ok(recipe::digest_of(recipe, kind, &self.body))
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
    /// What a store holds under a digest doesn't hash to it.
    Corrupt(Digest),
    /// A body put under fj1 that isn't canonical JSON, a bad kind or digest.
    Recipe(RecipeError),
    /// A ref name that isn't one (see `RefName`).
    BadRefName(String),
    /// Another swap of this ref is under way, or one stopped part way (its
    /// lock file is still there).
    Locked(PathBuf),
    /// A store or function supplied by a user failed.
    User(String),
    /// Something another object names isn't in the store.
    Missing(Digest),
}

impl fmt::Display for StoreError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            StoreError::Io { path, why } => write!(f, "{}: {why}", path.display()),
            StoreError::Corrupt(digest) => write!(f, "what's held under {digest} isn't it"),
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
            StoreError::Missing(digest) => write!(f, "the store has no {digest}"),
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

/// An object, if it hashes to the digest it was asked for by.
pub fn checked(digest: &Digest, object: Object) -> Result<Object, StoreError> {
    if object.digest_under(digest.recipe)? == *digest {
        Ok(object)
    } else {
        Err(StoreError::Corrupt(*digest))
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

/// Content by digest. A store keeps what it's given and never changes it:
/// the same digest always names the same object.
pub trait Store: Send + Sync {
    /// Keeps an object under its digest, already checked (see `put_object`).
    /// Keeping one already held does nothing.
    fn put(&self, digest: Digest, object: &Object) -> Result<(), StoreError>;

    fn get(&self, digest: &Digest) -> Result<Option<Object>, StoreError>;

    fn has(&self, digest: &Digest) -> Result<bool, StoreError> {
        Ok(self.get(digest)?.is_some())
    }

    /// Every digest held, in no order.
    fn digests(&self) -> Result<Vec<Digest>, StoreError>;

    /// Drops every object `keep` is false of, and says how many went: the
    /// one way anything leaves a store. A store that can't drop anything
    /// says so. `keep` mustn't use the store.
    fn retain(&self, keep: &KeepIf<'_>) -> Result<usize, StoreError> {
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
/// body must be canonical JSON, so its digest is the value's.
pub fn put_object(
    store: &dyn Store,
    recipe: Recipe,
    kind: Kind,
    body: &[u8],
) -> Result<Digest, StoreError> {
    if recipe == Recipe::Fj1 {
        let text = std::str::from_utf8(body)
            .map_err(|e| RecipeError::BadJson(format!("not UTF-8: {e}")))?;
        if canonical_json(&value_of_json(text)?) != body {
            return Err(RecipeError::BadJson("not in canonical form".into()).into());
        }
    }
    let digest = recipe::digest_of(recipe, kind, body);
    store.put(digest, &Object::new(kind, body))?;
    Ok(digest)
}

/// Puts a change, under its own digest.
pub fn put_change(store: &dyn Store, change: &Change) -> Result<Digest, StoreError> {
    store.put(change.digest(), &Object::new(CHANGE, &change.body()))?;
    Ok(change.digest())
}

/// The change a store holds under a digest, if any.
pub fn get_change(store: &dyn Store, digest: &Digest) -> Result<Option<Change>, StoreError> {
    let Some(object) = store.get(digest)? else {
        return Ok(None);
    };
    let change = (object.kind == CHANGE.name())
        .then(|| Change::of_body(&object.body))
        .flatten()
        .filter(|change| change.digest() == *digest);
    change.map(Some).ok_or(StoreError::Corrupt(*digest))
}

// endregion

// region: what placement sees

/// What a placement function sees of an object: its digest, kind and size,
/// and for a change its clock and replica. Whether it's final is the
/// function's to know (a horizon it holds, say).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Meta {
    pub digest: Digest,
    pub kind: String,
    pub size: usize,
    pub clock: Option<u64>,
    pub replica: Option<String>,
}

impl Meta {
    pub fn of(digest: Digest, object: &Object) -> Meta {
        let change = (object.kind == CHANGE.name())
            .then(|| Change::of_body(&object.body))
            .flatten();
        Meta {
            digest,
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
    objects: Mutex<DigestMap<Object>>,
}

impl MemoryStore {
    pub fn new() -> MemoryStore {
        MemoryStore::default()
    }
}

impl Store for MemoryStore {
    fn put(&self, digest: Digest, object: &Object) -> Result<(), StoreError> {
        lock(&self.objects)
            .entry(digest)
            .or_insert_with(|| object.clone());
        Ok(())
    }

    fn get(&self, digest: &Digest) -> Result<Option<Object>, StoreError> {
        Ok(lock(&self.objects).get(digest).cloned())
    }

    fn has(&self, digest: &Digest) -> Result<bool, StoreError> {
        Ok(lock(&self.objects).contains_key(digest))
    }

    fn digests(&self) -> Result<Vec<Digest>, StoreError> {
        Ok(lock(&self.objects).keys().copied().collect())
    }

    fn retain(&self, keep: &KeepIf<'_>) -> Result<usize, StoreError> {
        let mut objects = lock(&self.objects);
        let mut gone = Vec::new();
        for (digest, object) in objects.iter() {
            if !keep(&Meta::of(*digest, object))? {
                gone.push(*digest);
            }
        }
        for digest in &gone {
            objects.remove(digest);
        }
        Ok(gone.len())
    }
}

// endregion

// region: in a directory

/// A store in a directory, one file per object:
/// `<root>/objects/<recipe>/<2 hex>/<62 hex>`, holding `kind ‖ 0 ‖ body`.
/// A file is written once, to a temporary name and renamed into place, and
/// checked against its digest whenever it's read.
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

    fn path_of(&self, digest: &Digest) -> PathBuf {
        let hex = hex_of(&digest.bytes);
        self.root
            .join("objects")
            .join(digest.recipe.name())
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
    fn put(&self, digest: Digest, object: &Object) -> Result<(), StoreError> {
        let path = self.path_of(&digest);
        if path.exists() {
            return Ok(()); // same name, same content
        }
        write_whole(&path, &object.to_bytes())
    }

    fn get(&self, digest: &Digest) -> Result<Option<Object>, StoreError> {
        let path = self.path_of(digest);
        let bytes = match fs::read(&path) {
            Ok(bytes) => bytes,
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(io_error(&path)(error)),
        };
        let object = Object::of_bytes(&bytes).ok_or(StoreError::Corrupt(*digest))?;
        checked(digest, object).map(Some)
    }

    fn has(&self, digest: &Digest) -> Result<bool, StoreError> {
        Ok(self.path_of(digest).is_file())
    }

    fn digests(&self) -> Result<Vec<Digest>, StoreError> {
        let mut found = Vec::new();
        for recipe in Recipe::ALL {
            let dir = self.root.join("objects").join(recipe.name());
            for (prefix, rest) in names_two_deep(&dir)? {
                if let Ok(digest) = format!("{recipe}:{prefix}{rest}").parse() {
                    found.push(digest);
                }
            }
        }
        Ok(found)
    }

    fn retain(&self, keep: &KeepIf<'_>) -> Result<usize, StoreError> {
        let mut gone = Vec::new();
        for digest in self.digests()? {
            if let Some(object) = self.get(&digest)?
                && !keep(&Meta::of(digest, &object))?
            {
                gone.push(digest);
            }
        }
        for digest in &gone {
            let path = self.path_of(digest);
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

// region: a hydration cache

/// A store read through a cache in memory, bounded by bytes: the objects
/// read or put most recently, up to `budget` bytes. An object larger than
/// the budget is never cached.
pub struct Cached {
    store: SharedStore,
    budget: usize,
    held: Mutex<Recent>,
}

#[derive(Default)]
struct Recent {
    objects: DigestMap<(Object, u64)>,
    by_use: BTreeMap<u64, Digest>,
    uses: u64,
    bytes: usize,
}

impl Recent {
    fn touch(&mut self, digest: &Digest) -> Option<Object> {
        let (object, used) = self.objects.get_mut(digest)?;
        self.by_use.remove(used);
        self.uses += 1;
        *used = self.uses;
        self.by_use.insert(self.uses, *digest);
        Some(object.clone())
    }

    fn hold(&mut self, digest: Digest, object: &Object, budget: usize) {
        if object.size() > budget || self.touch(&digest).is_some() {
            return;
        }
        self.uses += 1;
        self.bytes += object.size();
        self.objects.insert(digest, (object.clone(), self.uses));
        self.by_use.insert(self.uses, digest);
        while self.bytes > budget {
            let (_, oldest) = self.by_use.pop_first().expect("over budget, so not empty");
            let (gone, _) = self.objects.remove(&oldest).expect("listed, so held");
            self.bytes -= gone.size();
        }
    }
}

impl Cached {
    pub fn new(store: SharedStore, budget: usize) -> Cached {
        Cached {
            store,
            budget,
            held: Mutex::default(),
        }
    }

    /// The bytes held in memory now.
    pub fn bytes_held(&self) -> usize {
        lock(&self.held).bytes
    }
}

impl Store for Cached {
    fn put(&self, digest: Digest, object: &Object) -> Result<(), StoreError> {
        self.store.put(digest, object)?;
        lock(&self.held).hold(digest, object, self.budget);
        Ok(())
    }

    fn get(&self, digest: &Digest) -> Result<Option<Object>, StoreError> {
        if let Some(object) = lock(&self.held).touch(digest) {
            return Ok(Some(object));
        }
        let found = self.store.get(digest)?;
        if let Some(object) = &found {
            lock(&self.held).hold(*digest, object, self.budget);
        }
        Ok(found)
    }

    fn has(&self, digest: &Digest) -> Result<bool, StoreError> {
        if lock(&self.held).objects.contains_key(digest) {
            return Ok(true);
        }
        self.store.has(digest)
    }

    fn digests(&self) -> Result<Vec<Digest>, StoreError> {
        self.store.digests()
    }

    fn retain(&self, keep: &KeepIf<'_>) -> Result<usize, StoreError> {
        let dropped = self.store.retain(keep)?;
        *lock(&self.held) = Recent::default();
        Ok(dropped)
    }
}

// endregion

// region: stores over stores

fn union_of(stores: &[&SharedStore]) -> Result<Vec<Digest>, StoreError> {
    let mut all = DigestSet::default();
    for store in stores {
        all.extend(store.digests()?);
    }
    Ok(all.into_iter().collect())
}

/// Reads through a fast store to a slow one, and writes to both. What's
/// read from the slow one is put in the fast one.
pub struct Layered {
    fast: SharedStore,
    slow: SharedStore,
}

impl Layered {
    pub fn new(fast: SharedStore, slow: SharedStore) -> Layered {
        Layered { fast, slow }
    }
}

impl Store for Layered {
    fn put(&self, digest: Digest, object: &Object) -> Result<(), StoreError> {
        self.slow.put(digest, object)?;
        self.fast.put(digest, object)
    }

    fn get(&self, digest: &Digest) -> Result<Option<Object>, StoreError> {
        if let Some(object) = self.fast.get(digest)? {
            return Ok(Some(object));
        }
        let found = self.slow.get(digest)?;
        if let Some(object) = &found {
            self.fast.put(*digest, object)?;
        }
        Ok(found)
    }

    fn has(&self, digest: &Digest) -> Result<bool, StoreError> {
        Ok(self.fast.has(digest)? || self.slow.has(digest)?)
    }

    fn digests(&self) -> Result<Vec<Digest>, StoreError> {
        union_of(&[&self.fast, &self.slow])
    }

    /// Drops from both; says how many went from the slow one.
    fn retain(&self, keep: &KeepIf<'_>) -> Result<usize, StoreError> {
        self.fast.retain(keep)?;
        self.slow.retain(keep)
    }
}

/// Decides where an object goes from what it is: the index of a store.
pub type Choose = Box<dyn Fn(&Meta) -> Result<usize, StoreError> + Send + Sync>;

/// Puts each object in the store `choose` picks for it, and reads from
/// whichever holds it.
pub struct Placed {
    choose: Choose,
    stores: Vec<SharedStore>,
}

impl Placed {
    pub fn new(choose: Choose, stores: Vec<SharedStore>) -> Placed {
        Placed { choose, stores }
    }
}

impl Store for Placed {
    fn put(&self, digest: Digest, object: &Object) -> Result<(), StoreError> {
        let index = (self.choose)(&Meta::of(digest, object))?;
        let store = self.stores.get(index).ok_or_else(|| {
            StoreError::User(format!(
                "placed: chose store {index}, of {}",
                self.stores.len()
            ))
        })?;
        store.put(digest, object)
    }

    fn get(&self, digest: &Digest) -> Result<Option<Object>, StoreError> {
        for store in &self.stores {
            if let Some(object) = store.get(digest)? {
                return Ok(Some(object));
            }
        }
        Ok(None)
    }

    fn has(&self, digest: &Digest) -> Result<bool, StoreError> {
        for store in &self.stores {
            if store.has(digest)? {
                return Ok(true);
            }
        }
        Ok(false)
    }

    fn digests(&self) -> Result<Vec<Digest>, StoreError> {
        union_of(&self.stores.iter().collect::<Vec<_>>())
    }

    fn retain(&self, keep: &KeepIf<'_>) -> Result<usize, StoreError> {
        let mut dropped = 0;
        for store in &self.stores {
            dropped += store.retain(keep)?;
        }
        Ok(dropped)
    }
}

/// Decides whether an object stays in memory.
pub type Keep = Box<dyn Fn(&Meta) -> Result<bool, StoreError> + Send + Sync>;

/// A store that also keeps in memory each object `keep` says to, from when
/// it's put or first read. The rest are read from the store each time.
pub struct Kept {
    keep: Keep,
    store: SharedStore,
    resident: Mutex<DigestMap<Object>>,
}

impl Kept {
    pub fn new(keep: Keep, store: SharedStore) -> Kept {
        Kept {
            keep,
            store,
            resident: Mutex::default(),
        }
    }

    /// How many objects are in memory now.
    pub fn resident(&self) -> usize {
        lock(&self.resident).len()
    }

    fn maybe_keep(&self, digest: Digest, object: &Object) -> Result<(), StoreError> {
        if (self.keep)(&Meta::of(digest, object))? {
            lock(&self.resident).insert(digest, object.clone());
        }
        Ok(())
    }
}

impl Store for Kept {
    fn put(&self, digest: Digest, object: &Object) -> Result<(), StoreError> {
        self.store.put(digest, object)?;
        self.maybe_keep(digest, object)
    }

    fn get(&self, digest: &Digest) -> Result<Option<Object>, StoreError> {
        if let Some(object) = lock(&self.resident).get(digest) {
            return Ok(Some(object.clone()));
        }
        let found = self.store.get(digest)?;
        if let Some(object) = &found {
            self.maybe_keep(*digest, object)?;
        }
        Ok(found)
    }

    fn has(&self, digest: &Digest) -> Result<bool, StoreError> {
        if lock(&self.resident).contains_key(digest) {
            return Ok(true);
        }
        self.store.has(digest)
    }

    fn digests(&self) -> Result<Vec<Digest>, StoreError> {
        self.store.digests()
    }

    fn retain(&self, keep: &KeepIf<'_>) -> Result<usize, StoreError> {
        let dropped = self.store.retain(keep)?;
        let mut resident = lock(&self.resident);
        let mut gone = Vec::new();
        for (digest, object) in resident.iter() {
            if !keep(&Meta::of(*digest, object))? {
                gone.push(*digest);
            }
        }
        for digest in &gone {
            resident.remove(digest);
        }
        Ok(dropped)
    }
}

// endregion

// region: Refs

/// A ref's name: parts split by '/', each of ASCII letters, digits, '.',
/// '_' and '-', none empty, none starting with '.' or ending in '.lock'
/// (so a name is always a safe relative path, and never a lock file).
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct RefName(String);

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

/// Names that point at digests: the only state that changes.
pub trait Refs: Send + Sync {
    fn read(&self, name: &RefName) -> Result<Option<Digest>, StoreError>;

    /// Points a name at `new` (None removes it) if it points at `expected`
    /// now (None: if it isn't there). False, and nothing changed, if not.
    fn swap(
        &self,
        name: &RefName,
        expected: Option<Digest>,
        new: Option<Digest>,
    ) -> Result<bool, StoreError>;

    /// Every name, sorted.
    fn names(&self) -> Result<Vec<RefName>, StoreError>;
}

pub type SharedRefs = Arc<dyn Refs>;

/// Refs in memory.
#[derive(Default)]
pub struct MemoryRefs {
    refs: Mutex<BTreeMap<RefName, Digest>>,
}

impl MemoryRefs {
    pub fn new() -> MemoryRefs {
        MemoryRefs::default()
    }
}

impl Refs for MemoryRefs {
    fn read(&self, name: &RefName) -> Result<Option<Digest>, StoreError> {
        Ok(lock(&self.refs).get(name).copied())
    }

    fn swap(
        &self,
        name: &RefName,
        expected: Option<Digest>,
        new: Option<Digest>,
    ) -> Result<bool, StoreError> {
        let mut refs = lock(&self.refs);
        if refs.get(name).copied() != expected {
            return Ok(false);
        }
        match new {
            Some(digest) => refs.insert(name.clone(), digest),
            None => refs.remove(name),
        };
        Ok(true)
    }

    fn names(&self) -> Result<Vec<RefName>, StoreError> {
        Ok(lock(&self.refs).keys().cloned().collect())
    }
}

/// Refs in a directory, as git keeps them: `<root>/refs/<name>` holds a
/// digest as text. A swap takes `<name>.lock` (made only if it isn't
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

fn read_ref(path: &Path) -> Result<Option<Digest>, StoreError> {
    match fs::read_to_string(path) {
        Ok(text) => Ok(Some(text.trim_end().parse()?)),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(io_error(path)(error)),
    }
}

impl Refs for DirRefs {
    fn read(&self, name: &RefName) -> Result<Option<Digest>, StoreError> {
        read_ref(&self.path_of(name))
    }

    fn swap(
        &self,
        name: &RefName,
        expected: Option<Digest>,
        new: Option<Digest>,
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
                Some(digest) => {
                    held.write_all(format!("{digest}\n").as_bytes())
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

    fn names(&self) -> Result<Vec<RefName>, StoreError> {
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

// endregion

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use crate::recipe::{BLOB, VALUE, hash_bytes};

    fn scratch(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "fancy_store_{name}_{}_{}",
            std::process::id(),
            TEMPORARY.fetch_add(1, Ordering::Relaxed)
        ));
        let _ = fs::remove_dir_all(&dir);
        dir
    }

    pub(crate) fn every_store_keeps_what_its_given(store: &dyn Store) {
        assert!(store.digests().unwrap().is_empty());
        let digest = put_object(store, Recipe::Fb1, BLOB, b"hello").unwrap();
        assert_eq!(digest, hash_bytes(BLOB, b"hello"));
        assert_eq!(
            put_object(store, Recipe::Fb1, BLOB, b"hello").unwrap(),
            digest
        );
        let empty = put_object(store, Recipe::Fb1, BLOB, b"").unwrap();
        let json = put_object(store, Recipe::Fj1, VALUE, br#"{"a":[1,2]}"#).unwrap();
        assert!(store.has(&digest).unwrap() && store.has(&empty).unwrap());
        assert_eq!(store.get(&digest).unwrap().unwrap().body.as_ref(), b"hello");
        assert_eq!(store.get(&empty).unwrap().unwrap().body.len(), 0);
        assert_eq!(store.get(&json).unwrap().unwrap().kind, "value");
        let missing = hash_bytes(BLOB, b"never put");
        assert!(!store.has(&missing).unwrap());
        assert_eq!(store.get(&missing).unwrap(), None);
        let mut held = store.digests().unwrap();
        held.sort();
        let mut want = vec![digest, empty, json];
        want.sort();
        assert_eq!(held, want);
        let change = Change::new(4, "r", b"\n\0payload", vec![digest]);
        assert_eq!(put_change(store, &change).unwrap(), change.digest());
        assert_eq!(get_change(store, &change.digest()).unwrap(), Some(change));
        assert_eq!(get_change(store, &missing).unwrap(), None);
        assert_eq!(
            get_change(store, &digest),
            Err(StoreError::Corrupt(digest)),
            "a blob isn't a change"
        );
    }

    /// What `every_store_keeps_what_its_given` leaves, less all but the
    /// change and the empty blob.
    pub(crate) fn every_store_drops_what_it_isnt_to_keep(store: &dyn Store) {
        every_store_keeps_what_its_given(store);
        let empty = hash_bytes(BLOB, b"");
        let change = |meta: &Meta| Ok(meta.kind == "change" || meta.digest == empty);
        assert_eq!(store.retain(&change).unwrap(), 2);
        assert_eq!(store.digests().unwrap().len(), 2);
        assert!(store.has(&empty).unwrap());
        assert!(!store.has(&hash_bytes(BLOB, b"hello")).unwrap());
        assert_eq!(store.get(&hash_bytes(BLOB, b"hello")).unwrap(), None);
        assert_eq!(store.retain(&change).unwrap(), 0);
        let refused = store.retain(&|_| Err(StoreError::User("no".into())));
        assert_eq!(refused, Err(StoreError::User("no".into())));
        assert_eq!(store.digests().unwrap().len(), 2, "a refusal drops nothing");
    }

    #[test]
    fn every_store_drops_what_its_told_to() {
        every_store_drops_what_it_isnt_to_keep(&MemoryStore::new());
        let root = scratch("drop");
        every_store_drops_what_it_isnt_to_keep(&DirStore::new(&root));
        fs::remove_dir_all(&root).unwrap();
        every_store_drops_what_it_isnt_to_keep(&Cached::new(Arc::new(MemoryStore::new()), 1 << 20));
        every_store_drops_what_it_isnt_to_keep(&Layered::new(
            Arc::new(MemoryStore::new()),
            Arc::new(MemoryStore::new()),
        ));
        every_store_drops_what_it_isnt_to_keep(&Placed::new(
            Box::new(|meta| Ok(usize::from(meta.size > 8))),
            vec![Arc::new(MemoryStore::new()), Arc::new(MemoryStore::new())],
        ));
        every_store_drops_what_it_isnt_to_keep(&Kept::new(
            Box::new(|_| Ok(true)),
            Arc::new(MemoryStore::new()),
        ));
    }

    #[test]
    fn a_store_that_cant_drop_says_so() {
        struct Forever(MemoryStore);
        impl Store for Forever {
            fn put(&self, digest: Digest, object: &Object) -> Result<(), StoreError> {
                self.0.put(digest, object)
            }
            fn get(&self, digest: &Digest) -> Result<Option<Object>, StoreError> {
                self.0.get(digest)
            }
            fn digests(&self) -> Result<Vec<Digest>, StoreError> {
                self.0.digests()
            }
        }
        let store = Forever(MemoryStore::new());
        assert!(matches!(
            store.retain(&|_| Ok(true)),
            Err(StoreError::User(_))
        ));
    }

    #[test]
    fn a_memory_store_keeps_what_its_given() {
        every_store_keeps_what_its_given(&MemoryStore::new());
    }

    #[test]
    fn a_directory_store_keeps_what_its_given() {
        let root = scratch("dir");
        every_store_keeps_what_its_given(&DirStore::new(&root));
        let again = DirStore::new(&root);
        assert_eq!(again.digests().unwrap().len(), 4, "it's all at rest");
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn a_directory_store_lays_out_like_git() {
        let root = scratch("layout");
        let store = DirStore::new(&root);
        let digest = put_object(&store, Recipe::Fb1, BLOB, b"x").unwrap();
        let hex = hex_of(&digest.bytes);
        let path = root.join("objects/fb1").join(&hex[..2]).join(&hex[2..]);
        assert_eq!(fs::read(&path).unwrap(), b"blob\0x");
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn a_directory_store_finds_a_damaged_file() {
        let root = scratch("damage");
        let store = DirStore::new(&root);
        let digest = put_object(&store, Recipe::Fb1, BLOB, b"good").unwrap();
        fs::write(store.path_of(&digest), b"blob\0evil").unwrap();
        assert_eq!(store.get(&digest), Err(StoreError::Corrupt(digest)));
        fs::write(store.path_of(&digest), b"no separator").unwrap();
        assert_eq!(store.get(&digest), Err(StoreError::Corrupt(digest)));
        fs::write(store.path_of(&digest), b"").unwrap();
        assert_eq!(store.get(&digest), Err(StoreError::Corrupt(digest)));
        // A stray file, and a write under way, aren't digests.
        let dir = root.join("objects/fb1/00");
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("short"), b"").unwrap();
        fs::write(dir.join(".partial.tmp"), b"").unwrap();
        assert_eq!(store.digests().unwrap(), vec![digest]);
        fs::remove_dir_all(root).unwrap();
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
        assert!(store.digests().unwrap().is_empty());
    }

    #[test]
    fn objects_round_trip_as_bytes() {
        let object = Object::new(BLOB, b"a\0b");
        assert_eq!(Object::of_bytes(&object.to_bytes()), Some(object));
        assert_eq!(Object::of_bytes(b"\0body"), None, "an empty kind");
        assert_eq!(Object::of_bytes(b"nothing"), None);
    }

    #[test]
    fn the_cache_stays_in_its_budget() {
        let under = Arc::new(MemoryStore::new());
        let cached = Cached::new(under.clone(), 100);
        let digests: Vec<Digest> = (0..20)
            .map(|i| put_object(&cached, Recipe::Fb1, BLOB, &[i; 20]).unwrap())
            .collect();
        assert!(cached.bytes_held() <= 100);
        assert_eq!(
            under.digests().unwrap().len(),
            20,
            "everything is put through"
        );
        for digest in &digests {
            assert!(cached.get(digest).unwrap().is_some());
            assert!(cached.bytes_held() <= 100);
        }
        let big = put_object(&cached, Recipe::Fb1, BLOB, &[9; 500]).unwrap();
        assert!(cached.bytes_held() <= 100, "too big to cache");
        assert!(cached.get(&big).unwrap().is_some());
        every_store_keeps_what_its_given(&Cached::new(Arc::new(MemoryStore::new()), 0));
    }

    #[test]
    fn the_cache_keeps_the_most_recent() {
        let cached = Cached::new(Arc::new(MemoryStore::new()), 3 * 25);
        let [a, b, c, d] =
            [1u8, 2, 3, 4].map(|i| put_object(&cached, Recipe::Fb1, BLOB, &[i; 20]).unwrap());
        cached.get(&a).unwrap(); // a is now newer than b
        let _ = d;
        let held = lock(&cached.held);
        assert!(held.objects.contains_key(&a) && !held.objects.contains_key(&b));
        assert!(held.objects.contains_key(&c));
    }

    #[test]
    fn layered_reads_through_and_fills_the_fast_store() {
        let fast = Arc::new(MemoryStore::new());
        let slow = Arc::new(MemoryStore::new());
        let deep = put_object(slow.as_ref(), Recipe::Fb1, BLOB, b"deep").unwrap();
        let layered = Layered::new(fast.clone(), slow.clone());
        assert!(!fast.has(&deep).unwrap());
        assert!(layered.get(&deep).unwrap().is_some());
        assert!(fast.has(&deep).unwrap(), "read through fills the fast one");
        let both = put_object(&layered, Recipe::Fb1, BLOB, b"both").unwrap();
        assert!(fast.has(&both).unwrap() && slow.has(&both).unwrap());
        assert_eq!(layered.digests().unwrap().len(), 2);
        every_store_keeps_what_its_given(&Layered::new(
            Arc::new(MemoryStore::new()),
            Arc::new(MemoryStore::new()),
        ));
    }

    #[test]
    fn placed_puts_each_where_chosen() {
        let small = Arc::new(MemoryStore::new());
        let large = Arc::new(MemoryStore::new());
        let choose: Choose = Box::new(|meta| Ok(usize::from(meta.size > 10)));
        let placed = Placed::new(choose, vec![small.clone(), large.clone()]);
        let s = put_object(&placed, Recipe::Fb1, BLOB, b"tiny").unwrap();
        let l = put_object(&placed, Recipe::Fb1, BLOB, b"a body of some length").unwrap();
        assert!(small.has(&s).unwrap() && !large.has(&s).unwrap());
        assert!(large.has(&l).unwrap() && !small.has(&l).unwrap());
        assert!(placed.get(&l).unwrap().is_some() && placed.has(&s).unwrap());
        let wild = Placed::new(Box::new(|_| Ok(7)), vec![small]);
        assert!(matches!(
            put_object(&wild, Recipe::Fb1, BLOB, b"x"),
            Err(StoreError::User(_))
        ));
    }

    #[test]
    fn placement_sees_a_changes_clock_and_replica() {
        let seen = Arc::new(Mutex::new(Vec::new()));
        let log = seen.clone();
        let choose: Choose = Box::new(move |meta| {
            lock(&log).push(meta.clone());
            Ok(0)
        });
        let placed = Placed::new(choose, vec![Arc::new(MemoryStore::new())]);
        let change = Change::new(12, "player-1", b"{}", vec![]);
        put_change(&placed, &change).unwrap();
        put_object(&placed, Recipe::Fb1, BLOB, b"x").unwrap();
        let seen = lock(&seen);
        assert_eq!(seen[0].clock, Some(12));
        assert_eq!(seen[0].replica.as_deref(), Some("player-1"));
        assert_eq!(
            (seen[0].kind.as_str(), seen[0].digest),
            ("change", change.digest())
        );
        assert_eq!((seen[1].clock, seen[1].size), (None, 6));
    }

    #[test]
    fn kept_keeps_in_memory_what_its_told_to() {
        let under = Arc::new(MemoryStore::new());
        let kept = Kept::new(Box::new(|meta| Ok(meta.kind == "change")), under.clone());
        put_object(&kept, Recipe::Fb1, BLOB, b"x").unwrap();
        let change = Change::new(1, "a", b"1", vec![]);
        put_change(&kept, &change).unwrap();
        assert_eq!(kept.resident(), 1);
        let before = Change::new(0, "a", b"0", vec![]);
        put_change(under.as_ref(), &before).unwrap();
        assert!(get_change(&kept, &before.digest()).unwrap().is_some());
        assert_eq!(kept.resident(), 2, "kept from when it's first read");
        let failing = Kept::new(Box::new(|_| Err(StoreError::User("no".into()))), under);
        assert!(put_object(&failing, Recipe::Fb1, BLOB, b"y").is_err());
    }

    fn every_refs_swaps_by_what_it_expects(refs: &dyn Refs) {
        let head = RefName::new("heads/player-1").unwrap();
        let [a, b] = [b"a", b"b"].map(|x| hash_bytes(BLOB, x));
        assert_eq!(refs.read(&head).unwrap(), None);
        assert!(
            !refs.swap(&head, Some(a), Some(b)).unwrap(),
            "it isn't there"
        );
        assert!(refs.swap(&head, None, Some(a)).unwrap());
        assert!(!refs.swap(&head, None, Some(b)).unwrap(), "it is there now");
        assert_eq!(refs.read(&head).unwrap(), Some(a));
        assert!(refs.swap(&head, Some(a), Some(b)).unwrap());
        assert_eq!(refs.read(&head).unwrap(), Some(b));
        let other = RefName::new("keyframe").unwrap();
        assert!(refs.swap(&other, None, Some(a)).unwrap());
        assert_eq!(refs.names().unwrap(), vec![head.clone(), other.clone()]);
        assert!(!refs.swap(&head, Some(a), None).unwrap());
        assert!(refs.swap(&head, Some(b), None).unwrap());
        assert_eq!(refs.read(&head).unwrap(), None);
        assert_eq!(refs.names().unwrap(), vec![other]);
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
        assert!(refs.read(&name).unwrap().is_some(), "at rest");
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
            refs.swap(&name, None, Some(a)),
            Err(StoreError::Locked(_))
        ));
        assert_eq!(refs.read(&name).unwrap(), None);
        assert!(refs.names().unwrap().is_empty(), "a lock isn't a ref");
        fs::remove_file(root.join("refs/head.lock")).unwrap();
        assert!(refs.swap(&name, None, Some(a)).unwrap());
        fs::write(root.join("refs/head"), b"not a digest").unwrap();
        assert!(matches!(refs.read(&name), Err(StoreError::Recipe(_))));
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
                            refs.swap(&name, None, Some(hash_bytes(BLOB, &[i]))),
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

    #[test]
    fn many_objects_at_rest() {
        let root = scratch("many");
        let store = DirStore::new(&root);
        let start = std::time::Instant::now();
        let digests: Vec<Digest> = (0..2000u32)
            .map(|i| put_object(&store, Recipe::Fb1, BLOB, &i.to_le_bytes()).unwrap())
            .collect();
        let put = start.elapsed();
        let start = std::time::Instant::now();
        for digest in &digests {
            assert!(store.get(digest).unwrap().is_some());
        }
        let got = start.elapsed();
        assert_eq!(store.digests().unwrap().len(), 2000);
        eprintln!("dir store, 2000 objects: put {put:?}, get {got:?}");
        fs::remove_dir_all(root).unwrap();
    }
}
