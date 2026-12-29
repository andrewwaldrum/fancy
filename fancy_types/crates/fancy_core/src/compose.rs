//! Stores over stores, each a `Store` itself: `Cached` (a hydration
//! cache bounded by bytes), `Layered` (fast over slow), `Placed` (each
//! object to the store a function chooses) and `Kept` (some objects held
//! in memory).

use std::collections::BTreeMap;
use std::sync::Mutex;

use crate::recipe::{ByHash, Hash, Hashes};
use crate::store::{KeepIf, Meta, Object, SharedStore, Store, StoreError, lock};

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
    objects: ByHash<(Object, u64)>,
    by_use: BTreeMap<u64, Hash>,
    uses: u64,
    bytes: usize,
}

impl Recent {
    fn touch(&mut self, hash: &Hash) -> Option<Object> {
        let (object, used) = self.objects.get_mut(hash)?;
        self.by_use.remove(used);
        self.uses += 1;
        *used = self.uses;
        self.by_use.insert(self.uses, *hash);
        Some(object.clone())
    }

    fn hold(&mut self, hash: Hash, object: &Object, budget: usize) {
        if object.size() > budget || self.touch(&hash).is_some() {
            return;
        }
        self.uses += 1;
        self.bytes += object.size();
        self.objects.insert(hash, (object.clone(), self.uses));
        self.by_use.insert(self.uses, hash);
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
    fn put(&self, hash: Hash, object: &Object) -> Result<(), StoreError> {
        self.store.put(hash, object)?;
        lock(&self.held).hold(hash, object, self.budget);
        Ok(())
    }

    fn get(&self, hash: &Hash) -> Result<Option<Object>, StoreError> {
        if let Some(object) = lock(&self.held).touch(hash) {
            return Ok(Some(object));
        }
        let found = self.store.get(hash)?;
        if let Some(object) = &found {
            lock(&self.held).hold(*hash, object, self.budget);
        }
        Ok(found)
    }

    fn has(&self, hash: &Hash) -> Result<bool, StoreError> {
        if lock(&self.held).objects.contains_key(hash) {
            return Ok(true);
        }
        self.store.has(hash)
    }

    fn hashes(&self) -> Result<Vec<Hash>, StoreError> {
        self.store.hashes()
    }

    fn retain(&self, keep: &KeepIf<'_>) -> Result<usize, StoreError> {
        let dropped = self.store.retain(keep)?;
        *lock(&self.held) = Recent::default();
        Ok(dropped)
    }
}

// endregion

// region: stores over stores

fn union_of(stores: &[&SharedStore]) -> Result<Vec<Hash>, StoreError> {
    let mut all = Hashes::default();
    for store in stores {
        all.extend(store.hashes()?);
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
    fn put(&self, hash: Hash, object: &Object) -> Result<(), StoreError> {
        self.slow.put(hash, object)?;
        self.fast.put(hash, object)
    }

    fn get(&self, hash: &Hash) -> Result<Option<Object>, StoreError> {
        if let Some(object) = self.fast.get(hash)? {
            return Ok(Some(object));
        }
        let found = self.slow.get(hash)?;
        if let Some(object) = &found {
            self.fast.put(*hash, object)?;
        }
        Ok(found)
    }

    fn has(&self, hash: &Hash) -> Result<bool, StoreError> {
        Ok(self.fast.has(hash)? || self.slow.has(hash)?)
    }

    fn hashes(&self) -> Result<Vec<Hash>, StoreError> {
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
    fn put(&self, hash: Hash, object: &Object) -> Result<(), StoreError> {
        let index = (self.choose)(&Meta::of(hash, object))?;
        let store = self.stores.get(index).ok_or_else(|| {
            StoreError::User(format!(
                "placed: chose store {index}, of {}",
                self.stores.len()
            ))
        })?;
        store.put(hash, object)
    }

    fn get(&self, hash: &Hash) -> Result<Option<Object>, StoreError> {
        for store in &self.stores {
            if let Some(object) = store.get(hash)? {
                return Ok(Some(object));
            }
        }
        Ok(None)
    }

    fn has(&self, hash: &Hash) -> Result<bool, StoreError> {
        for store in &self.stores {
            if store.has(hash)? {
                return Ok(true);
            }
        }
        Ok(false)
    }

    fn hashes(&self) -> Result<Vec<Hash>, StoreError> {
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
    resident: Mutex<ByHash<Object>>,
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

    fn maybe_keep(&self, hash: Hash, object: &Object) -> Result<(), StoreError> {
        if (self.keep)(&Meta::of(hash, object))? {
            lock(&self.resident).insert(hash, object.clone());
        }
        Ok(())
    }
}

impl Store for Kept {
    fn put(&self, hash: Hash, object: &Object) -> Result<(), StoreError> {
        self.store.put(hash, object)?;
        self.maybe_keep(hash, object)
    }

    fn get(&self, hash: &Hash) -> Result<Option<Object>, StoreError> {
        if let Some(object) = lock(&self.resident).get(hash) {
            return Ok(Some(object.clone()));
        }
        let found = self.store.get(hash)?;
        if let Some(object) = &found {
            self.maybe_keep(*hash, object)?;
        }
        Ok(found)
    }

    fn has(&self, hash: &Hash) -> Result<bool, StoreError> {
        if lock(&self.resident).contains_key(hash) {
            return Ok(true);
        }
        self.store.has(hash)
    }

    fn hashes(&self) -> Result<Vec<Hash>, StoreError> {
        self.store.hashes()
    }

    fn retain(&self, keep: &KeepIf<'_>) -> Result<usize, StoreError> {
        let dropped = self.store.retain(keep)?;
        let mut resident = lock(&self.resident);
        let mut gone = Vec::new();
        for (hash, object) in resident.iter() {
            if !keep(&Meta::of(*hash, object))? {
                gone.push(*hash);
            }
        }
        for hash in &gone {
            resident.remove(hash);
        }
        Ok(dropped)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::change::Change;
    use crate::recipe::{BLOB, Recipe};
    use crate::store::tests::every_store_keeps_what_its_given;
    use crate::store::{MemoryStore, get_change, put_change, put_object};
    use std::sync::Arc;

    #[test]
    fn the_cache_stays_in_its_budget() {
        let under = Arc::new(MemoryStore::new());
        let cached = Cached::new(under.clone(), 100);
        let hashes: Vec<Hash> = (0..20)
            .map(|i| put_object(&cached, Recipe::Fb1, BLOB, &[i; 20]).unwrap())
            .collect();
        assert!(cached.bytes_held() <= 100);
        assert_eq!(
            under.hashes().unwrap().len(),
            20,
            "everything is put through"
        );
        for hash in &hashes {
            assert!(cached.get(hash).unwrap().is_some());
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
        assert_eq!(layered.hashes().unwrap().len(), 2);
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
            (seen[0].kind.as_str(), seen[0].hash),
            ("change", change.hash())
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
        assert!(get_change(&kept, &before.hash()).unwrap().is_some());
        assert_eq!(kept.resident(), 2, "kept from when it's first read");
        let failing = Kept::new(Box::new(|_| Err(StoreError::User("no".into()))), under);
        assert!(put_object(&failing, Recipe::Fb1, BLOB, b"y").is_err());
    }
}
