//! A log at rest: its changes in a store, and a head that says which.
//!
//! A head is an fj1 object of kind `head`:
//!
//! ```text
//! {"base": clock | null,          the keyframe's clock, if rebased
//!  "changes": [hash, ...],      the changes held, in apply order
//!  "clock": n,                    the latest clock the log has seen
//!  "previous": hash | null,     the head this one replaced
//!  "retired": [[hash, clock]],  dropped on purpose, sorted
//!  "state": hash}               the log-state it starts from
//! ```
//!
//! A ref names the latest head. Heads chain by `previous`, so older history
//! stays reachable at rest after it leaves memory: changes a keyframe
//! folded in are still in the store, listed by an earlier head.

use serde_json::{Value, json};

use crate::change::Change;
use crate::log::{Log, LogError, Rules};
use crate::recipe::{HEAD, Hash, Hashes, LOG_STATE, Recipe, canonical_json};
use crate::refs::{RefName, Refs};
use crate::store::{self, Store, StoreError};

/// A log at rest, as a head lists it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Head {
    pub base: Option<u64>,
    pub changes: Vec<Hash>,
    pub clock: u64,
    pub previous: Option<Hash>,
    pub retired: Vec<(Hash, u64)>,
    pub state: Hash,
}

impl Head {
    /// The head of a log whose start state is at `state`.
    pub fn of_log<R: Rules>(log: &Log<R>, state: Hash, previous: Option<Hash>) -> Head {
        let mut retired: Vec<(Hash, u64)> =
            log.retired_with_clocks().map(|(d, c)| (*d, c)).collect();
        retired.sort();
        Head {
            base: log.base(),
            changes: log.changes().map(Change::hash).collect(),
            clock: log.clock(),
            previous,
            retired,
            state,
        }
    }

    pub fn to_json(&self) -> Value {
        let text = |d: &Hash| Value::String(d.to_string());
        json!({
            "base": self.base,
            "changes": self.changes.iter().map(text).collect::<Vec<_>>(),
            "clock": self.clock,
            "previous": self.previous.as_ref().map(text),
            "retired": self.retired.iter().map(|(d, c)| json!([text(d), c])).collect::<Vec<_>>(),
            "state": text(&self.state),
        })
    }

    /// Reads a head's JSON; None if it isn't one.
    pub fn of_json(value: &Value) -> Option<Head> {
        let map = value.as_object()?;
        if map.len() != 6 {
            return None;
        }
        let hash = |v: &Value| v.as_str()?.parse::<Hash>().ok();
        let maybe = |v: &Value, read: &dyn Fn(&Value) -> Option<_>| match v {
            Value::Null => Some(None),
            v => read(v).map(Some),
        };
        let base = maybe(map.get("base")?, &|v| v.as_u64())?;
        let previous = match map.get("previous")? {
            Value::Null => None,
            v => Some(hash(v)?),
        };
        let changes = map
            .get("changes")?
            .as_array()?
            .iter()
            .map(hash)
            .collect::<Option<Vec<_>>>()?;
        let retired = map
            .get("retired")?
            .as_array()?
            .iter()
            .map(|pair| match pair.as_array()?.as_slice() {
                [d, c] => Some((hash(d)?, c.as_u64()?)),
                _ => None,
            })
            .collect::<Option<Vec<_>>>()?;
        Some(Head {
            base,
            changes,
            clock: map.get("clock")?.as_u64()?,
            previous,
            retired,
            state: hash(map.get("state")?)?,
        })
    }
}

/// The hash a head has.
pub fn hash_head(head: &Head) -> Hash {
    crate::recipe::hash_of_body(Recipe::Fj1, HEAD, &canonical_json(&head.to_json()))
}

/// Puts a head, and names it.
pub fn put_head(store: &dyn Store, head: &Head) -> Result<Hash, StoreError> {
    let body = canonical_json(&head.to_json());
    store::put_object(store, Recipe::Fj1, HEAD, &body)
}

/// The head under a hash. `Missing` if it isn't held, `Corrupt` if what's
/// held there isn't a head.
pub fn get_head(store: &dyn Store, hash: &Hash) -> Result<Head, StoreError> {
    let object = store.get_object(hash)?.ok_or(StoreError::Missing(*hash))?;
    let corrupt = || StoreError::Corrupt(*hash);
    if object.kind != HEAD.name() {
        return Err(corrupt());
    }
    let text = std::str::from_utf8(&object.body).map_err(|_| corrupt())?;
    let value = crate::recipe::serde_value_of_json(text).map_err(|_| corrupt())?;
    Head::of_json(&value).ok_or_else(corrupt)
}

/// Puts every change a log holds that the store doesn't. Returns how many
/// it put.
pub fn put_log_changes<R: Rules>(log: &Log<R>, store: &dyn Store) -> Result<usize, StoreError> {
    let mut count = 0;
    for change in log.changes() {
        if !store.has_object(&change.hash())? {
            store::put_change(store, change)?;
            count += 1;
        }
    }
    Ok(count)
}

/// The changes of a head that a log would take: those it doesn't hold,
/// hasn't retired, and that aren't at or before its base. Each is read
/// from the store; `Missing` if one isn't there.
pub fn changes_missing_from_log<R: Rules>(
    log: &Log<R>,
    store: &dyn Store,
    head: &Head,
) -> Result<Vec<Change>, StoreError> {
    let mut taken = Vec::new();
    for hash in &head.changes {
        if log.has_change(hash) || log.is_retired(hash) {
            continue;
        }
        let change = store::get_change(store, hash)?.ok_or(StoreError::Missing(*hash))?;
        if log.base().is_none_or(|base| change.clock() > base) {
            taken.push(change);
        }
    }
    Ok(taken)
}

/// Every head from one back through those it replaced, newest first. A
/// head that loops back on itself is read once.
pub fn head_history(store: &dyn Store, from: &Hash) -> Result<Vec<Hash>, StoreError> {
    let mut seen = Hashes::default();
    let mut heads = Vec::new();
    let mut next = Some(*from);
    while let Some(hash) = next {
        if !seen.insert(hash) {
            break;
        }
        heads.push(hash);
        next = get_head(store, &hash)?.previous;
    }
    Ok(heads)
}

// region: a log at rest

/// How a log's start state is kept at rest: as JSON, and back.
pub trait StateCodec<R: Rules> {
    /// A state as JSON. It must not change the state.
    fn to_json(&self, state: &R::State) -> Result<Value, R::Error>;
    /// The state a JSON value stands for.
    fn of_json(&self, json: &Value) -> Result<R::State, R::Error>;
}

/// What went wrong putting a log at rest, or taking it back.
#[derive(Debug)]
pub enum RestError<E> {
    Store(StoreError),
    /// A rule or the codec failed, or a keyframe was older than the base.
    Log(LogError<E>),
    /// Neither the log nor this head has a keyframe, and they started
    /// from different initial states.
    OtherInitial {
        head: Hash,
    },
}

impl<E> From<StoreError> for RestError<E> {
    fn from(error: StoreError) -> Self {
        RestError::Store(error)
    }
}

impl<E> From<LogError<E>> for RestError<E> {
    fn from(error: LogError<E>) -> Self {
        RestError::Log(error)
    }
}

type Rested<T, R> = Result<T, RestError<<R as Rules>::Error>>;

/// A save: the head the ref names now, and the changes taken on the way
/// from what it named before.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Saved {
    pub head: Hash,
    pub taken: Vec<Change>,
}

/// The hash of a log's initial state, kept as JSON: a log-state value.
fn initial_hash<R: Rules>(log: &Log<R>, codec: &dyn StateCodec<R>) -> Rested<(Hash, Value), R> {
    let json = codec.to_json(log.initial()).map_err(LogError::Rule)?;
    Ok((crate::recipe::hash_value(LOG_STATE, &json), json))
}

/// Takes what a head holds that a log lacks, and returns the changes it took.
///
/// If the head starts from a newer keyframe than the log, the log rebases
/// onto it first; if neither has one, both must start from the same
/// initial state. Then it takes the head's changes after its base, what the
/// head retired, and its clock.
pub fn take_head<R: Rules>(
    log: &mut Log<R>,
    store: &dyn Store,
    codec: &dyn StateCodec<R>,
    hash: &Hash,
) -> Rested<Vec<Change>, R> {
    take_read_head(log, store, codec, hash, &get_head(store, hash)?)
}

/// `take_head`, with the head already read.
fn take_read_head<R: Rules>(
    log: &mut Log<R>,
    store: &dyn Store,
    codec: &dyn StateCodec<R>,
    hash: &Hash,
    head: &Head,
) -> Rested<Vec<Change>, R> {
    match (head.base, log.base()) {
        (Some(base), ours) if ours.is_none_or(|ours| base > ours) => {
            let json = get_log_state(store, &head.state)?;
            let state = codec.of_json(&json).map_err(LogError::Rule)?;
            log.rebase_onto(base, &state)?;
        }
        (None, None) if initial_hash(log, codec)?.0 != head.state => {
            return Err(RestError::OtherInitial { head: *hash });
        }
        _ => {}
    }
    let taken = changes_missing_from_log(log, store, head)?;
    for (retired, clock) in &head.retired {
        log.retire_change(*retired, *clock);
    }
    log.merge_changes(taken.iter().cloned())?;
    log.see_clock(head.clock);
    Ok(taken)
}

/// Takes what the head a ref names holds (see `take_head`). None, and nothing
/// taken, if the ref isn't there.
pub fn load_log<R: Rules>(
    log: &mut Log<R>,
    store: &dyn Store,
    refs: &dyn Refs,
    name: &RefName,
    codec: &dyn StateCodec<R>,
) -> Rested<Option<Saved>, R> {
    let Some(head) = refs.read_ref(name)? else {
        return Ok(None);
    };
    let taken = take_head(log, store, codec, &head)?;
    Ok(Some(Saved { head, taken }))
}

/// Puts a log at rest under a name: its changes, its start state and a
/// head, then points the ref at the head.
///
/// What the ref pointed at is taken first, so nothing saved there is lost;
/// if another save moves the ref meanwhile, that is taken too and the swap
/// tried again. Saving a log with nothing new leaves the ref where it is.
pub fn save_log<R: Rules>(
    log: &mut Log<R>,
    store: &dyn Store,
    refs: &dyn Refs,
    name: &RefName,
    codec: &dyn StateCodec<R>,
) -> Rested<Saved, R> {
    let mut taken = Vec::new();
    loop {
        let current = refs.read_ref(name)?;
        let held = match current {
            Some(current) => {
                let held = get_head(store, &current)?;
                taken.extend(take_read_head(log, store, codec, &current, &held)?);
                Some(held)
            }
            None => None,
        };
        let (_, json) = initial_hash(log, codec)?;
        let state = put_log_state(store, &json)?;
        let mut head = Head::of_log(log, state, held.as_ref().and_then(|h| h.previous));
        if let Some(current) = current
            && held.as_ref() == Some(&head)
        {
            // Nothing new: the head would be the one there.
            return Ok(Saved {
                head: current,
                taken,
            });
        }
        head.previous = current;
        put_log_changes(log, store)?;
        let hash = put_head(store, &head)?;
        if refs.swap_ref(name, current, Some(hash))? {
            return Ok(Saved { head: hash, taken });
        }
    }
}

/// Folds history through a clock into a keyframe, and saves: first as it
/// is, so a head lists every change, then rebased onto the keyframe at
/// `through`. The changes folded in leave memory and stay at rest, listed
/// by the head before. Call it only up to a horizon, as for any keyframe.
pub fn settle_log<R: Rules>(
    log: &mut Log<R>,
    store: &dyn Store,
    refs: &dyn Refs,
    name: &RefName,
    through: u64,
    codec: &dyn StateCodec<R>,
) -> Rested<Saved, R> {
    let mut saved = save_log(log, store, refs, name, codec)?;
    let state = log.state_through(Some(through))?;
    log.rebase_onto(through, &state)?;
    let again = save_log(log, store, refs, name, codec)?;
    saved.taken.extend(again.taken);
    Ok(Saved {
        head: again.head,
        taken: saved.taken,
    })
}

/// A head's changes, in its apply order, read from the store. `Missing`
/// if the head or one of its changes isn't held.
pub fn changes_of_head(store: &dyn Store, hash: &Hash) -> Result<Vec<Change>, StoreError> {
    get_head(store, hash)?
        .changes
        .iter()
        .map(|hash| store::get_change(store, hash)?.ok_or(StoreError::Missing(*hash)))
        .collect()
}

/// Puts a log-state value.
fn put_log_state(store: &dyn Store, json: &Value) -> Result<Hash, StoreError> {
    store::put_object(store, Recipe::Fj1, LOG_STATE, &canonical_json(json))
}

/// The log-state value under a hash. `Missing` if it isn't held,
/// `Corrupt` if what's held there isn't one.
fn get_log_state(store: &dyn Store, hash: &Hash) -> Result<Value, StoreError> {
    let object = store.get_object(hash)?.ok_or(StoreError::Missing(*hash))?;
    let corrupt = || StoreError::Corrupt(*hash);
    if object.kind != LOG_STATE.name() {
        return Err(corrupt());
    }
    let text = std::str::from_utf8(&object.body).map_err(|_| corrupt())?;
    crate::recipe::serde_value_of_json(text).map_err(|_| corrupt())
}

// endregion

#[cfg(test)]
mod tests {
    use super::*;
    use crate::change::ClockOrder;
    use crate::recipe::{BLOB, hash_bytes};
    use crate::store::MemoryStore;

    struct Sum;

    impl Rules for Sum {
        type State = i64;
        type Key = ClockOrder;
        type Error = String;

        fn order_key(&self, change: &Change) -> Result<ClockOrder, String> {
            Ok(ClockOrder::of_change(change))
        }

        fn hash_undone_by(&self, _: &Change) -> Result<Option<Hash>, String> {
            Ok(None)
        }

        fn step_state(&self, state: i64, change: &Change) -> Result<i64, String> {
            let n: i64 = std::str::from_utf8(change.payload())
                .unwrap()
                .parse()
                .unwrap();
            Ok(state + n)
        }

        fn snapshot_state(&self, state: &i64) -> Result<i64, String> {
            Ok(*state)
        }
    }

    fn written(n: usize) -> Log<Sum> {
        let mut log = Log::new(Sum, 0);
        for _ in 0..n {
            log.write_change("a", b"1").unwrap();
        }
        log
    }

    #[test]
    fn a_head_round_trips_as_json() {
        let mut log = written(5);
        let first = log.changes().next().unwrap().clone();
        log.retire_change(first.hash(), 9);
        let state = hash_bytes(BLOB, b"state");
        let head = Head::of_log(&log, state, Some(hash_bytes(BLOB, b"before")));
        assert_eq!(head.changes.len(), 4);
        assert_eq!(head.retired, vec![(first.hash(), 9)]);
        assert_eq!(Head::of_json(&head.to_json()), Some(head));
    }

    #[test]
    fn what_isnt_a_head_is_refused() {
        let state = hash_bytes(BLOB, b"s").to_string();
        for bad in [
            json!(null),
            json!([]),
            json!({}),
            json!({"base": null, "changes": [], "clock": 0, "previous": null, "retired": [], "state": "x"}),
            json!({"base": -1, "changes": [], "clock": 0, "previous": null, "retired": [], "state": state}),
            json!({"base": null, "changes": [1], "clock": 0, "previous": null, "retired": [], "state": state}),
            json!({"base": null, "changes": [], "clock": 0, "previous": null, "retired": [[state]], "state": state}),
            json!({"base": null, "changes": [], "clock": 0, "previous": null, "retired": [], "state": state, "more": 1}),
        ] {
            assert_eq!(Head::of_json(&bad), None, "{bad}");
        }
    }

    #[test]
    fn a_log_comes_back_from_its_head() {
        let store = MemoryStore::new();
        let log = written(100);
        put_log_changes(&log, &store).unwrap();
        let state = hash_bytes(BLOB, b"0");
        let hash = put_head(&store, &Head::of_log(&log, state, None)).unwrap();
        let head = get_head(&store, &hash).unwrap();
        let mut again = Log::new(Sum, 0);
        let taken = changes_missing_from_log(&again, &store, &head).unwrap();
        assert_eq!(taken.len(), 100);
        again.merge_changes(taken).unwrap();
        assert_eq!(*again.state().unwrap(), 100);
        assert!(
            changes_missing_from_log(&again, &store, &head)
                .unwrap()
                .is_empty()
        );
    }

    #[test]
    fn a_missing_change_or_head_is_said() {
        let store = MemoryStore::new();
        let log = written(3);
        let head = Head::of_log(&log, hash_bytes(BLOB, b"s"), None);
        let hash = put_head(&store, &head).unwrap();
        let fresh = Log::new(Sum, 0);
        assert!(matches!(
            changes_missing_from_log(&fresh, &store, &head),
            Err(StoreError::Missing(_))
        ));
        let nowhere = hash_bytes(BLOB, b"nowhere");
        assert_eq!(
            get_head(&store, &nowhere),
            Err(StoreError::Missing(nowhere))
        );
        let blob = store::put_object(&store, Recipe::Fb1, BLOB, b"x").unwrap();
        assert_eq!(get_head(&store, &blob), Err(StoreError::Corrupt(blob)));
        assert_eq!(head_history(&store, &hash).unwrap(), vec![hash]);
    }

    #[test]
    fn heads_chain_back() {
        let store = MemoryStore::new();
        let mut log = written(1);
        let state = hash_bytes(BLOB, b"s");
        let mut previous = None;
        let mut heads = Vec::new();
        for _ in 0..5 {
            log.write_change("a", b"1").unwrap();
            let hash = put_head(&store, &Head::of_log(&log, state, previous)).unwrap();
            heads.push(hash);
            previous = Some(hash);
        }
        heads.reverse();
        assert_eq!(head_history(&store, &heads[0]).unwrap(), heads);
    }

    // region: a log at rest

    use crate::refs::MemoryRefs;
    use std::sync::Mutex;

    /// Sum's state as a JSON number.
    struct AsNumber;

    impl StateCodec<Sum> for AsNumber {
        fn to_json(&self, state: &i64) -> Result<Value, String> {
            Ok(json!(state))
        }

        fn of_json(&self, json: &Value) -> Result<i64, String> {
            json.as_i64().ok_or_else(|| format!("not a number: {json}"))
        }
    }

    fn name(text: &str) -> RefName {
        RefName::new(text).unwrap()
    }

    fn sum(log: &mut Log<Sum>) -> i64 {
        *log.state().unwrap()
    }

    #[test]
    fn a_saved_log_loads_again() {
        let (store, refs) = (MemoryStore::new(), MemoryRefs::new());
        let mut mine = written(20);
        let saved = save_log(&mut mine, &store, &refs, &name("heads/a"), &AsNumber).unwrap();
        assert!(saved.taken.is_empty());
        assert_eq!(refs.read_ref(&name("heads/a")).unwrap(), Some(saved.head));
        let mut again = Log::new(Sum, 0);
        let loaded = load_log(&mut again, &store, &refs, &name("heads/a"), &AsNumber).unwrap();
        assert_eq!(loaded.unwrap().taken.len(), 20);
        assert_eq!(sum(&mut again), 20);
        assert_eq!(again.clock(), 20);
        assert_eq!(changes_of_head(&store, &saved.head).unwrap().len(), 20);
        assert_eq!(
            load_log(&mut again, &store, &refs, &name("nothing"), &AsNumber).unwrap(),
            None
        );
    }

    #[test]
    fn saving_nothing_new_leaves_the_ref() {
        let (store, refs) = (MemoryStore::new(), MemoryRefs::new());
        let mut mine = written(3);
        let first = save_log(&mut mine, &store, &refs, &name("h"), &AsNumber).unwrap();
        let again = save_log(&mut mine, &store, &refs, &name("h"), &AsNumber).unwrap();
        assert_eq!(first.head, again.head);
        assert_eq!(head_history(&store, &again.head).unwrap(), vec![first.head]);
        mine.write_change("a", b"1").unwrap();
        let third = save_log(&mut mine, &store, &refs, &name("h"), &AsNumber).unwrap();
        assert_eq!(
            head_history(&store, &third.head).unwrap(),
            vec![third.head, first.head]
        );
    }

    #[test]
    fn two_logs_saving_under_one_name_merge() {
        let (store, refs) = (MemoryStore::new(), MemoryRefs::new());
        let mut a = written(2);
        let mut b = Log::new(Sum, 0);
        for _ in 0..3 {
            b.write_change("b", b"10").unwrap();
        }
        save_log(&mut a, &store, &refs, &name("h"), &AsNumber).unwrap();
        let saved = save_log(&mut b, &store, &refs, &name("h"), &AsNumber).unwrap();
        assert_eq!(saved.taken.len(), 2);
        assert_eq!(sum(&mut b), 32);
        load_log(&mut a, &store, &refs, &name("h"), &AsNumber).unwrap();
        assert_eq!(sum(&mut a), 32);
    }

    /// Refs that move a name to another head the first time a swap is tried,
    /// as a save racing this one would.
    struct Raced {
        inner: MemoryRefs,
        other: Mutex<Option<Hash>>,
    }

    impl Refs for Raced {
        fn read_ref(&self, name: &RefName) -> Result<Option<Hash>, StoreError> {
            self.inner.read_ref(name)
        }

        fn swap_ref(
            &self,
            name: &RefName,
            expected: Option<Hash>,
            new: Option<Hash>,
        ) -> Result<bool, StoreError> {
            if let Some(other) = self.other.lock().unwrap().take() {
                assert!(self.inner.swap_ref(name, expected, Some(other))?);
                return Ok(false);
            }
            self.inner.swap_ref(name, expected, new)
        }

        fn list_names(&self) -> Result<Vec<RefName>, StoreError> {
            self.inner.list_names()
        }
    }

    #[test]
    fn a_save_raced_takes_the_other_and_tries_again() {
        let store = MemoryStore::new();
        let mut other = Log::new(Sum, 0);
        other.write_change("b", b"100").unwrap();
        let elsewhere = MemoryRefs::new();
        let theirs = save_log(&mut other, &store, &elsewhere, &name("h"), &AsNumber).unwrap();
        let refs = Raced {
            inner: MemoryRefs::new(),
            other: Mutex::new(Some(theirs.head)),
        };
        let mut mine = written(1);
        let saved = save_log(&mut mine, &store, &refs, &name("h"), &AsNumber).unwrap();
        assert_eq!(saved.taken.len(), 1);
        assert_eq!(sum(&mut mine), 101);
        assert_eq!(refs.read_ref(&name("h")).unwrap(), Some(saved.head));
        assert_eq!(
            head_history(&store, &saved.head).unwrap(),
            vec![saved.head, theirs.head]
        );
    }

    #[test]
    fn another_initial_state_is_refused() {
        let (store, refs) = (MemoryStore::new(), MemoryRefs::new());
        save_log(&mut written(1), &store, &refs, &name("h"), &AsNumber).unwrap();
        let mut five = Log::new(Sum, 5);
        for result in [
            load_log(&mut five, &store, &refs, &name("h"), &AsNumber).map(|_| ()),
            save_log(&mut five, &store, &refs, &name("h"), &AsNumber).map(|_| ()),
        ] {
            assert!(matches!(result, Err(RestError::OtherInitial { .. })));
        }
        assert_eq!(five.changes().count(), 0);
    }

    #[test]
    fn settling_folds_history_into_a_keyframe_kept_at_rest() {
        let (store, refs) = (MemoryStore::new(), MemoryRefs::new());
        let mut mine = written(10);
        let saved = settle_log(&mut mine, &store, &refs, &name("h"), 6, &AsNumber).unwrap();
        assert_eq!(mine.base(), Some(6));
        assert_eq!(mine.changes().count(), 4);
        assert_eq!(sum(&mut mine), 10);
        let heads = head_history(&store, &saved.head).unwrap();
        assert_eq!(heads.len(), 2);
        assert_eq!(changes_of_head(&store, &heads[1]).unwrap().len(), 10);
        let mut again = Log::new(Sum, 0);
        load_log(&mut again, &store, &refs, &name("h"), &AsNumber).unwrap();
        assert_eq!((again.base(), sum(&mut again)), (Some(6), 10));
        assert_eq!(again.changes().count(), 4);
    }

    #[test]
    fn what_a_head_needs_and_lacks_is_said() {
        let (store, refs) = (MemoryStore::new(), MemoryRefs::new());
        let mut mine = written(10);
        let saved = settle_log(&mut mine, &store, &refs, &name("h"), 6, &AsNumber).unwrap();
        let head = get_head(&store, &saved.head).unwrap();
        // A head whose state is a blob, not a log-state value.
        let blob = store::put_object(&store, Recipe::Fb1, BLOB, b"x").unwrap();
        let odd = put_head(
            &store,
            &Head {
                state: blob,
                ..head.clone()
            },
        )
        .unwrap();
        let taken = take_head(&mut Log::new(Sum, 0), &store, &AsNumber, &odd);
        assert!(matches!(
            taken,
            Err(RestError::Store(StoreError::Corrupt(_)))
        ));
        // A state the codec can't read.
        let text = put_log_state(&store, &json!("ten")).unwrap();
        let odd = put_head(
            &store,
            &Head {
                state: text,
                ..head.clone()
            },
        )
        .unwrap();
        let taken = take_head(&mut Log::new(Sum, 0), &store, &AsNumber, &odd);
        assert!(matches!(taken, Err(RestError::Log(LogError::Rule(_)))));
        // A change not held.
        let fresh = MemoryStore::new();
        put_head(&fresh, &head).unwrap();
        let nowhere = hash_bytes(BLOB, b"nowhere");
        for result in [
            changes_of_head(&fresh, &saved.head),
            changes_of_head(&store, &nowhere),
        ] {
            assert!(matches!(result, Err(StoreError::Missing(_))));
        }
    }

    #[test]
    #[ignore = "performance: scripts/test_performance runs it, in release"]
    fn saving_many_heads_is_quick() {
        let (store, refs) = (MemoryStore::new(), MemoryRefs::new());
        let mut mine = written(0);
        let started = std::time::Instant::now();
        for _ in 0..30 {
            for _ in 0..100 {
                mine.write_change("a", b"1").unwrap();
            }
            save_log(&mut mine, &store, &refs, &name("h"), &AsNumber).unwrap();
        }
        let took = started.elapsed();
        let head = refs.read_ref(&name("h")).unwrap().unwrap();
        assert_eq!(head_history(&store, &head).unwrap().len(), 30);
        // 30 saves of a log growing to 3k changes. A head lists every change,
        // so saves together cost the square of the log's size: about 0.05 s
        // in release, 0.5 s in debug.
        assert!(took.as_secs_f64() < 10.0, "{took:?}");
    }

    // endregion
}
