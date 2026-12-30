//! A packed store: many objects to a file.
//!
//! `<root>/packs/<n>.pack` is a header, then records one after another:
//!
//! ```text
//! u32 LE size ‖ recipe (1 byte) ‖ hash (32 bytes) ‖ kind ‖ 0 ‖ body
//! ```
//!
//! where `size` counts everything after it. Records are only ever appended,
//! so a put is one write to an open file, not a file of its own. Where each
//! object is (the index) lives in memory: it's built by reading the packs
//! the first time it's needed, and brought up to date by reading what's
//! been appended since, whenever a hash isn't found.
//!
//! Appends take `<root>/packs/lock`, so processes can share a store. A
//! record a crash cut short ends its pack: reading stops there, and the
//! next put starts a new pack. A pack past `PACK_LIMIT` bytes is full, and
//! the next put starts a new one too.
//!
//! `retain_objects` writes what it keeps to a new pack and removes the old ones.
//! It is the one way anything leaves.

use std::collections::btree_map::Entry;
use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, File, OpenOptions};
use std::io::{self, BufWriter, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use crate::recipe::{ByHash, Hash, Recipe};
use crate::store::{
    KeepIf, Meta, Object, Store, StoreError, check_object_hash, io_error, lock, visible_names,
};

/// What starts every pack: its format.
pub const PACK_HEADER: &[u8; 8] = b"fpack 1\n";

/// A pack this many bytes long takes no more.
pub const PACK_LIMIT: u64 = 1 << 26;

/// Size, recipe and hash: what's in front of an object in a record.
const RECORD_HEAD: usize = 4 + 1 + 32;

// region: records

fn recipe_byte(recipe: Recipe) -> u8 {
    let index = Recipe::ALL.iter().position(|&r| r == recipe);
    u8::try_from(index.expect("every recipe is in ALL")).expect("few recipes")
}

/// An object as a record, or an error if it's too big for one.
fn record_of(hash: &Hash, object: &Object) -> Result<Vec<u8>, StoreError> {
    let size = 1 + 32 + object.size();
    let size_field = u32::try_from(size).map_err(|_| {
        StoreError::User(format!(
            "{hash} is {} bytes: too big for a pack",
            object.size()
        ))
    })?;
    let mut record = Vec::with_capacity(4 + size);
    record.extend_from_slice(&size_field.to_le_bytes());
    record.push(recipe_byte(hash.recipe));
    record.extend_from_slice(&hash.bytes);
    record.extend_from_slice(object.kind.as_bytes());
    record.push(0);
    record.extend_from_slice(&object.body);
    Ok(record)
}

#[cfg(unix)]
fn read_at(file: &File, offset: u64, buffer: &mut [u8]) -> io::Result<()> {
    use std::os::unix::fs::FileExt;
    file.read_exact_at(buffer, offset)
}

#[cfg(windows)]
fn read_at(file: &File, offset: u64, buffer: &mut [u8]) -> io::Result<()> {
    use std::os::windows::fs::FileExt;
    let mut done = 0;
    while done < buffer.len() {
        match file.seek_read(&mut buffer[done..], offset + done as u64)? {
            0 => return Err(io::ErrorKind::UnexpectedEof.into()),
            n => done += n,
        }
    }
    Ok(())
}

// endregion

// region: what's open

/// A pack, open for reading, and how far it's been read.
struct Pack {
    file: Arc<File>,
    /// The end of its last whole record.
    scanned_to: u64,
    /// A record runs past its end: cut short, or being written now.
    torn: bool,
}

/// Where an object is: its pack, and the offset and length of
/// `kind ‖ 0 ‖ body` there.
#[derive(Clone, Copy, Debug)]
struct Place {
    pack: u64,
    offset: u64,
    len: usize,
}

#[derive(Default)]
struct Packs {
    packs: BTreeMap<u64, Pack>,
    index: ByHash<Place>,
    /// The pack this store appends to, and its handle for appending.
    append: Option<(u64, File)>,
    /// `packs/lock`, once opened.
    lock: Option<Arc<File>>,
}

/// `packs/lock`, held until dropped.
struct Held(Arc<File>);

impl Drop for Held {
    fn drop(&mut self) {
        let _ = self.0.unlock();
    }
}

/// Indexes the records appended to a pack since it was last read.
fn scan(
    number: u64,
    pack: &mut Pack,
    index: &mut ByHash<Place>,
    path: &Path,
) -> Result<(), StoreError> {
    let len = pack.file.metadata().map_err(io_error(path))?.len();
    if len <= pack.scanned_to {
        return Ok(());
    }
    let start = pack.scanned_to;
    let mut bytes = vec![0; usize::try_from(len - start).expect("a pack fits in memory")];
    read_at(&pack.file, start, &mut bytes).map_err(io_error(path))?;
    let mut at = 0;
    if start == 0 {
        if bytes.len() < PACK_HEADER.len() {
            pack.torn = true;
            return Ok(());
        }
        if !bytes.starts_with(PACK_HEADER) {
            return Err(io_error(path)(io::Error::other("not a pack")));
        }
        at = PACK_HEADER.len();
    }
    while let Some(head) = bytes.get(at..at + RECORD_HEAD) {
        let size = u32::from_le_bytes(head[..4].try_into().expect("4 bytes")) as usize;
        if bytes.len() - at - 4 < size {
            break; // cut short, or being written
        }
        let recipe = Recipe::ALL.get(usize::from(head[4]));
        let (Some(&recipe), true) = (recipe, size > 33 + 1) else {
            let offset = start + at as u64;
            return Err(io_error(path)(io::Error::other(format!(
                "a damaged record at byte {offset}"
            ))));
        };
        let hash = Hash {
            recipe,
            bytes: head[5..].try_into().expect("32 bytes"),
        };
        index.entry(hash).or_insert(Place {
            pack: number,
            offset: start + (at + RECORD_HEAD) as u64,
            len: size - 33,
        });
        at += 4 + size;
    }
    pack.scanned_to = start + at as u64;
    pack.torn = pack.scanned_to < len;
    Ok(())
}

/// The numbers of the packs in a directory, skipping anything else.
fn pack_numbers(dir: &Path) -> Result<BTreeSet<u64>, StoreError> {
    Ok(visible_names(dir)?
        .iter()
        .filter_map(|name| name.strip_suffix(".pack")?.parse().ok())
        .collect())
}

// endregion

// region: PackStore

/// A store in a directory, many objects to a file (see the module).
pub struct PackStore {
    root: PathBuf,
    held: Mutex<Packs>,
}

impl PackStore {
    /// A store at a directory, made when the first object is put.
    pub fn new(root: impl Into<PathBuf>) -> PackStore {
        PackStore {
            root: root.into(),
            held: Mutex::default(),
        }
    }

    pub fn root(&self) -> &Path {
        &self.root
    }

    fn dir(&self) -> PathBuf {
        self.root.join("packs")
    }

    fn path_of(&self, number: u64) -> PathBuf {
        self.dir().join(format!("{number}.pack"))
    }

    /// Brings the index up to what the packs hold now.
    fn refresh(&self, held: &mut Packs) -> Result<(), StoreError> {
        let numbers = pack_numbers(&self.dir())?;
        if held.packs.keys().any(|n| !numbers.contains(n)) {
            // Repacked: what's indexed may be in another pack now.
            *held = Packs {
                lock: held.lock.take(),
                ..Packs::default()
            };
        }
        for number in numbers {
            let path = self.path_of(number);
            let pack = match held.packs.entry(number) {
                Entry::Occupied(open) => open.into_mut(),
                Entry::Vacant(slot) => match File::open(&path) {
                    Ok(file) => slot.insert(Pack {
                        file: Arc::new(file),
                        scanned_to: 0,
                        torn: false,
                    }),
                    Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
                    Err(e) => return Err(io_error(&path)(e)),
                },
            };
            scan(number, pack, &mut held.index, &path)?;
        }
        Ok(())
    }

    fn take_lock(&self, held: &mut Packs) -> Result<Held, StoreError> {
        let path = self.dir().join("lock");
        if held.lock.is_none() {
            fs::create_dir_all(self.dir()).map_err(io_error(&self.dir()))?;
            let file = OpenOptions::new()
                .create(true)
                .append(true)
                .open(&path)
                .map_err(io_error(&path))?;
            held.lock = Some(Arc::new(file));
        }
        let file = held.lock.clone().expect("just opened");
        file.lock().map_err(io_error(&path))?;
        Ok(Held(file))
    }

    /// The pack to append to, with what others appended to it indexed:
    /// the one it was appending to while that's whole and not full, else
    /// the newest, else a new one. Under the lock.
    fn appending_to(&self, held: &mut Packs) -> Result<u64, StoreError> {
        let open = |held: &mut Packs, number: u64| -> Result<bool, StoreError> {
            let path = self.path_of(number);
            let Some(pack) = held.packs.get_mut(&number) else {
                return Ok(false);
            };
            scan(number, pack, &mut held.index, &path)?;
            Ok(!pack.torn && pack.scanned_to < PACK_LIMIT)
        };
        if let Some(number) = held.append.as_ref().map(|(n, _)| *n)
            && self.path_of(number).exists()
            && open(held, number)?
        {
            return Ok(number);
        }
        self.refresh(held)?;
        let newest = held.packs.last_key_value().map(|(n, _)| *n);
        if let Some(number) = newest
            && open(held, number)?
        {
            let path = self.path_of(number);
            let file = OpenOptions::new()
                .append(true)
                .open(&path)
                .map_err(io_error(&path))?;
            held.append = Some((number, file));
            return Ok(number);
        }
        self.start_pack(held, newest.map_or(1, |n| n + 1))
    }

    fn start_pack(&self, held: &mut Packs, number: u64) -> Result<u64, StoreError> {
        let path = self.path_of(number);
        let mut file = OpenOptions::new()
            .read(true)
            .append(true)
            .create_new(true)
            .open(&path)
            .map_err(io_error(&path))?;
        file.write_all(PACK_HEADER).map_err(io_error(&path))?;
        let reading = file.try_clone().map_err(io_error(&path))?;
        let pack = Pack {
            file: Arc::new(reading),
            scanned_to: PACK_HEADER.len() as u64,
            torn: false,
        };
        held.packs.insert(number, pack);
        held.append = Some((number, file));
        Ok(number)
    }

    fn read_place(&self, file: &File, hash: &Hash, place: Place) -> Result<Object, StoreError> {
        let mut bytes = vec![0; place.len];
        read_at(file, place.offset, &mut bytes).map_err(io_error(&self.path_of(place.pack)))?;
        let object = Object::of_bytes(&bytes).ok_or(StoreError::Corrupt(*hash))?;
        check_object_hash(hash, object)
    }

    /// How many packs there are now.
    pub fn pack_count(&self) -> Result<usize, StoreError> {
        Ok(pack_numbers(&self.dir())?.len())
    }
}

impl Store for PackStore {
    fn put_object(&self, hash: Hash, object: &Object) -> Result<(), StoreError> {
        let mut held = lock(&self.held);
        if held.index.contains_key(&hash) {
            return Ok(());
        }
        let record = record_of(&hash, object)?;
        let _lock = self.take_lock(&mut held)?;
        let number = self.appending_to(&mut held)?;
        if held.index.contains_key(&hash) {
            return Ok(()); // another process put it
        }
        let path = self.path_of(number);
        let Packs {
            packs,
            index,
            append,
            ..
        } = &mut *held;
        let (_, file) = append.as_mut().expect("appending_to opened it");
        file.write_all(&record).map_err(io_error(&path))?;
        let pack = packs.get_mut(&number).expect("open");
        index.insert(
            hash,
            Place {
                pack: number,
                offset: pack.scanned_to + RECORD_HEAD as u64,
                len: record.len() - RECORD_HEAD,
            },
        );
        pack.scanned_to += record.len() as u64;
        Ok(())
    }

    fn get_object(&self, hash: &Hash) -> Result<Option<Object>, StoreError> {
        let (file, place) = {
            let mut held = lock(&self.held);
            if !held.index.contains_key(hash) {
                self.refresh(&mut held)?;
            }
            let Some(&place) = held.index.get(hash) else {
                return Ok(None);
            };
            (held.packs[&place.pack].file.clone(), place)
        };
        self.read_place(&file, hash, place).map(Some)
    }

    fn has_object(&self, hash: &Hash) -> Result<bool, StoreError> {
        let mut held = lock(&self.held);
        if !held.index.contains_key(hash) {
            self.refresh(&mut held)?;
        }
        Ok(held.index.contains_key(hash))
    }

    fn hashes(&self) -> Result<Vec<Hash>, StoreError> {
        let mut held = lock(&self.held);
        self.refresh(&mut held)?;
        Ok(held.index.keys().copied().collect())
    }

    /// Writes what `keep` keeps to a new pack, then removes the others. With
    /// nothing to drop and one whole pack, writes nothing. `keep` mustn't
    /// use this store.
    fn retain_objects(&self, keep: &KeepIf<'_>) -> Result<usize, StoreError> {
        let mut held = lock(&self.held);
        let _lock = self.take_lock(&mut held)?;
        self.refresh(&mut held)?;
        let mut places: Vec<(Hash, Place)> = held.index.iter().map(|(d, p)| (*d, *p)).collect();
        places.sort_by_key(|(_, place)| (place.pack, place.offset));
        let mut kept = Vec::new();
        for (hash, place) in places.iter() {
            let object = self.read_place(&held.packs[&place.pack].file, hash, *place)?;
            if keep(&Meta::of_object(*hash, &object))? {
                kept.push((*hash, object));
            }
        }
        let dropped = places.len() - kept.len();
        let whole = held.packs.len() <= 1 && held.packs.values().all(|p| !p.torn);
        if dropped == 0 && whole {
            return Ok(0);
        }
        let number = held.packs.last_key_value().map_or(1, |(n, _)| n + 1);
        let path = self.path_of(number);
        let temporary = self.dir().join(format!(".{number}.pack.tmp"));
        let written = (|| {
            let file = File::create(&temporary)?;
            let mut out = BufWriter::new(&file);
            out.write_all(PACK_HEADER)?;
            for (hash, object) in &kept {
                out.write_all(&record_of(hash, object).map_err(io::Error::other)?)?;
            }
            out.flush()?;
            drop(out);
            file.sync_all()?; // the old packs go next: this must be at rest
            fs::rename(&temporary, &path)
        })();
        if let Err(error) = written {
            let _ = fs::remove_file(&temporary);
            return Err(io_error(&path)(error));
        }
        for old in held.packs.keys().copied().collect::<Vec<_>>() {
            let old = self.path_of(old);
            fs::remove_file(&old).map_err(io_error(&old))?;
        }
        self.refresh(&mut held)?;
        Ok(dropped)
    }
}

// endregion

#[cfg(test)]
mod tests {
    use super::*;
    use crate::change::Change;
    use crate::recipe::BLOB;
    use crate::store::{get_change, put_change, put_object};
    use std::sync::atomic::{AtomicU64, Ordering};

    static SCRATCH: AtomicU64 = AtomicU64::new(0);

    fn scratch(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "fancy_pack_{name}_{}_{}",
            std::process::id(),
            SCRATCH.fetch_add(1, Ordering::Relaxed)
        ));
        let _ = fs::remove_dir_all(&dir);
        dir
    }

    fn blob(store: &dyn Store, bytes: &[u8]) -> Hash {
        put_object(store, Recipe::Fb1, BLOB, bytes).unwrap()
    }

    #[test]
    fn a_pack_store_keeps_what_its_given() {
        let root = scratch("keeps");
        crate::store::tests::every_store_keeps_what_its_given(&PackStore::new(&root));
        let again = PackStore::new(&root);
        assert_eq!(again.hashes().unwrap().len(), 4, "it's all at rest");
        assert_eq!(again.pack_count().unwrap(), 1, "in one file");
        let other = scratch("drops");
        crate::store::tests::every_store_drops_what_it_isnt_to_keep(&PackStore::new(&other));
        fs::remove_dir_all(other).unwrap();
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn a_pack_is_a_header_then_records() {
        let root = scratch("layout");
        let store = PackStore::new(&root);
        let hash = blob(&store, b"x");
        let bytes = fs::read(root.join("packs/1.pack")).unwrap();
        let mut want = PACK_HEADER.to_vec();
        want.extend_from_slice(&(33u32 + 6).to_le_bytes());
        want.push(1); // fb1
        want.extend_from_slice(&hash.bytes);
        want.extend_from_slice(b"blob\0x");
        assert_eq!(bytes, want);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn two_stores_on_one_directory_see_each_other() {
        let root = scratch("two");
        let (a, b) = (PackStore::new(&root), PackStore::new(&root));
        let from_a = blob(&a, b"from a");
        assert!(b.has_object(&from_a).unwrap(), "b reads what a appended");
        let from_b = blob(&b, b"from b");
        assert_eq!(
            a.get_object(&from_b).unwrap().unwrap().body.as_ref(),
            b"from b"
        );
        blob(&a, b"from b"); // already there: not written again
        assert_eq!(a.hashes().unwrap().len(), 2);
        assert_eq!(a.pack_count().unwrap(), 1, "both append to one pack");
        let len = fs::metadata(root.join("packs/1.pack")).unwrap().len();
        assert_eq!(len, (PACK_HEADER.len() + 2 * (37 + 5 + 6)) as u64);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn a_cut_short_record_ends_its_pack() {
        let root = scratch("torn");
        let store = PackStore::new(&root);
        let whole = blob(&store, b"whole");
        drop(store);
        let pack = root.join("packs/1.pack");
        let mut file = OpenOptions::new().append(true).open(&pack).unwrap();
        file.write_all(&100u32.to_le_bytes()).unwrap();
        file.write_all(&[1; 40]).unwrap(); // 44 of 104 bytes: a crash
        let store = PackStore::new(&root);
        assert_eq!(store.hashes().unwrap(), vec![whole]);
        let after = blob(&store, b"after the crash");
        assert_eq!(store.pack_count().unwrap(), 2, "a new pack, after the cut");
        let again = PackStore::new(&root);
        assert!(again.has_object(&whole).unwrap() && again.has_object(&after).unwrap());
        assert_eq!(again.retain_objects(&|_| Ok(true)).unwrap(), 0);
        assert_eq!(again.pack_count().unwrap(), 1, "retain packs them together");
        assert_eq!(again.hashes().unwrap().len(), 2);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn damage_is_found() {
        let root = scratch("damage");
        let store = PackStore::new(&root);
        let hash = blob(&store, b"good");
        let pack = root.join("packs/1.pack");
        let mut bytes = fs::read(&pack).unwrap();
        let last = bytes.len() - 1;
        bytes[last] = b'X'; // the body
        fs::write(&pack, &bytes).unwrap();
        assert_eq!(store.get_object(&hash), Err(StoreError::Corrupt(hash)));
        assert_eq!(
            store.retain_objects(&|_| Ok(true)),
            Err(StoreError::Corrupt(hash)),
            "retain won't carry damage forward"
        );
        bytes[PACK_HEADER.len() + 4] = 9; // no such recipe
        fs::write(&pack, &bytes).unwrap();
        assert!(matches!(
            PackStore::new(&root).hashes(),
            Err(StoreError::Io { why, .. }) if why.contains("damaged record")
        ));
        fs::write(&pack, b"not a pack at all").unwrap();
        assert!(matches!(
            PackStore::new(&root).hashes(),
            Err(StoreError::Io { why, .. }) if why == "not a pack"
        ));
        fs::write(&pack, b"fpa").unwrap(); // a header being written
        assert!(PackStore::new(&root).hashes().unwrap().is_empty());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn stray_files_are_not_packs() {
        let root = scratch("stray");
        let store = PackStore::new(&root);
        fs::create_dir_all(root.join("packs")).unwrap();
        for name in ["notes.txt", "x.pack", ".2.pack.tmp", "-1.pack"] {
            fs::write(root.join("packs").join(name), b"junk").unwrap();
        }
        assert!(store.hashes().unwrap().is_empty());
        let hash = blob(&store, b"x");
        assert_eq!(store.hashes().unwrap(), vec![hash]);
        assert!(
            PackStore::new(root.join("never"))
                .hashes()
                .unwrap()
                .is_empty()
        );
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn retain_drops_what_isnt_kept() {
        let root = scratch("retain");
        let store = PackStore::new(&root);
        let changes: Vec<Change> = (0..10)
            .map(|clock| Change::new(clock, "r", b"{}", vec![]))
            .collect();
        for change in &changes {
            put_change(&store, change).unwrap();
        }
        let other = blob(&store, b"not a change");
        let late = |meta: &Meta| Ok(meta.clock.is_none_or(|clock| clock >= 6));
        assert_eq!(store.retain_objects(&late).unwrap(), 6);
        assert_eq!(store.pack_count().unwrap(), 1);
        assert!(root.join("packs/2.pack").exists(), "a new pack");
        assert!(store.has_object(&other).unwrap());
        assert_eq!(get_change(&store, &changes[3].hash()).unwrap(), None);
        assert_eq!(
            get_change(&store, &changes[7].hash()).unwrap().as_ref(),
            Some(&changes[7])
        );
        assert_eq!(
            store.retain_objects(&late).unwrap(),
            0,
            "nothing more to drop"
        );
        assert!(root.join("packs/2.pack").exists(), "and nothing rewritten");
        put_change(&store, &changes[3]).unwrap();
        assert!(
            store.has_object(&changes[3].hash()).unwrap(),
            "it can come back"
        );
        let refused = store.retain_objects(&|_| Err(StoreError::User("no".into())));
        assert_eq!(refused, Err(StoreError::User("no".into())));
        assert_eq!(store.hashes().unwrap().len(), 6, "a refusal drops nothing");
        assert_eq!(store.retain_objects(&|_| Ok(false)).unwrap(), 6);
        assert!(store.hashes().unwrap().is_empty());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn a_store_finds_a_retain_another_made() {
        let root = scratch("others");
        let (a, b) = (PackStore::new(&root), PackStore::new(&root));
        let gone = blob(&a, b"gone");
        let stays = blob(&a, b"stays");
        assert!(b.has_object(&gone).unwrap());
        b.retain_objects(&|meta| Ok(meta.hash == stays)).unwrap();
        let next = blob(&a, b"next"); // a's pack is gone: it finds b's
        assert_eq!(a.pack_count().unwrap(), 1);
        assert!(b.has_object(&next).unwrap() && a.has_object(&stays).unwrap());
        let mut held = a.hashes().unwrap();
        held.sort();
        let mut want = vec![stays, next];
        want.sort();
        assert_eq!(held, want);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn a_full_pack_starts_another() {
        let root = scratch("full");
        let store = PackStore::new(&root);
        let big = vec![7u8; (PACK_LIMIT / 2) as usize];
        let one = blob(&store, &big);
        let two = blob(&store, &big[1..]);
        let three = blob(&store, b"after");
        assert_eq!(store.pack_count().unwrap(), 2);
        for hash in [one, two, three] {
            assert!(PackStore::new(&root).get_object(&hash).unwrap().is_some());
        }
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn threads_and_stores_put_at_once() {
        let root = scratch("race");
        let stores: Vec<Arc<PackStore>> = (0..4).map(|_| Arc::new(PackStore::new(&root))).collect();
        std::thread::scope(|scope| {
            for (i, store) in stores.iter().enumerate() {
                for t in 0..2u32 {
                    let store = store.clone();
                    scope.spawn(move || {
                        for n in 0..200u32 {
                            // half the writes collide with another thread's
                            let body = [(n % 100).to_le_bytes(), (i as u32 * 2 + t).to_le_bytes()];
                            blob(store.as_ref(), body.as_flattened());
                            blob(store.as_ref(), &n.to_le_bytes());
                        }
                    });
                }
            }
        });
        let fresh = PackStore::new(&root);
        assert_eq!(fresh.hashes().unwrap().len(), 8 * 100 + 200);
        for hash in fresh.hashes().unwrap() {
            assert!(fresh.get_object(&hash).unwrap().is_some());
        }
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    #[ignore = "performance: scripts/test_performance runs it, in release"]
    fn many_objects_in_packs() {
        let root = scratch("many");
        let store = PackStore::new(&root);
        let start = std::time::Instant::now();
        let hashes: Vec<Hash> = (0..10_000u32)
            .map(|i| blob(&store, &i.to_le_bytes()))
            .collect();
        let put = start.elapsed();
        let start = std::time::Instant::now();
        let fresh = PackStore::new(&root);
        assert_eq!(fresh.hashes().unwrap().len(), 10_000);
        let opened = start.elapsed();
        let start = std::time::Instant::now();
        for hash in &hashes {
            assert!(fresh.get_object(hash).unwrap().is_some());
        }
        let got = start.elapsed();
        let start = std::time::Instant::now();
        fresh
            .retain_objects(&|meta| Ok(meta.hash.bytes[0] < 128))
            .unwrap();
        let retained = start.elapsed();
        eprintln!(
            "pack store, 10k objects: put {put:?}, open {opened:?}, get {got:?}, \
             retain half {retained:?}; {} files",
            fs::read_dir(root.join("packs")).unwrap().count(),
        );
        fs::remove_dir_all(root).unwrap();
    }
}
