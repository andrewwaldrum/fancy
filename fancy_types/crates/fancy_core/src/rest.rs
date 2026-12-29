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
use crate::log::{Log, Rules};
use crate::recipe::{HEAD, Hash, Hashes, Recipe, canonical_json};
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
        let mut retired: Vec<(Hash, u64)> = log.retired_at().map(|(d, c)| (*d, c)).collect();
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
pub fn head_hash(head: &Head) -> Hash {
    crate::recipe::hash_of(Recipe::Fj1, HEAD, &canonical_json(&head.to_json()))
}

/// Puts a head, and names it.
pub fn put_head(store: &dyn Store, head: &Head) -> Result<Hash, StoreError> {
    let body = canonical_json(&head.to_json());
    store::put_object(store, Recipe::Fj1, HEAD, &body)
}

/// The head under a hash. `Missing` if it isn't held, `Corrupt` if what's
/// held there isn't a head.
pub fn get_head(store: &dyn Store, hash: &Hash) -> Result<Head, StoreError> {
    let object = store.get(hash)?.ok_or(StoreError::Missing(*hash))?;
    let corrupt = || StoreError::Corrupt(*hash);
    if object.kind != HEAD.name() {
        return Err(corrupt());
    }
    let text = std::str::from_utf8(&object.body).map_err(|_| corrupt())?;
    let value = crate::recipe::value_of_json(text).map_err(|_| corrupt())?;
    Head::of_json(&value).ok_or_else(corrupt)
}

/// Puts every change a log holds. Returns how many.
pub fn put_changes<R: Rules>(log: &Log<R>, store: &dyn Store) -> Result<usize, StoreError> {
    let mut count = 0;
    for change in log.changes() {
        store::put_change(store, change)?;
        count += 1;
    }
    Ok(count)
}

/// The changes of a head that a log would take: those it doesn't hold,
/// hasn't retired, and that aren't at or before its base. Each is read
/// from the store; `Missing` if one isn't there.
pub fn changes_to_take<R: Rules>(
    log: &Log<R>,
    store: &dyn Store,
    head: &Head,
) -> Result<Vec<Change>, StoreError> {
    let mut taken = Vec::new();
    for hash in &head.changes {
        if log.holds(hash) || log.is_retired(hash) {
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
pub fn history(store: &dyn Store, from: &Hash) -> Result<Vec<Hash>, StoreError> {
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

        fn key(&self, change: &Change) -> Result<ClockOrder, String> {
            Ok(ClockOrder::of(change))
        }

        fn undoes(&self, _: &Change) -> Result<Option<Hash>, String> {
            Ok(None)
        }

        fn step(&self, state: i64, change: &Change) -> Result<i64, String> {
            let n: i64 = std::str::from_utf8(change.payload())
                .unwrap()
                .parse()
                .unwrap();
            Ok(state + n)
        }

        fn snapshot(&self, state: &i64) -> Result<i64, String> {
            Ok(*state)
        }
    }

    fn written(n: usize) -> Log<Sum> {
        let mut log = Log::new(Sum, 0);
        for _ in 0..n {
            log.write("a", b"1").unwrap();
        }
        log
    }

    #[test]
    fn a_head_round_trips_as_json() {
        let mut log = written(5);
        let first = log.changes().next().unwrap().clone();
        log.retire(first.hash(), 9);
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
        put_changes(&log, &store).unwrap();
        let state = hash_bytes(BLOB, b"0");
        let hash = put_head(&store, &Head::of_log(&log, state, None)).unwrap();
        let head = get_head(&store, &hash).unwrap();
        let mut again = Log::new(Sum, 0);
        let taken = changes_to_take(&again, &store, &head).unwrap();
        assert_eq!(taken.len(), 100);
        again.merge(taken).unwrap();
        assert_eq!(*again.value().unwrap(), 100);
        assert!(changes_to_take(&again, &store, &head).unwrap().is_empty());
    }

    #[test]
    fn a_missing_change_or_head_is_said() {
        let store = MemoryStore::new();
        let log = written(3);
        let head = Head::of_log(&log, hash_bytes(BLOB, b"s"), None);
        let hash = put_head(&store, &head).unwrap();
        let fresh = Log::new(Sum, 0);
        assert!(matches!(
            changes_to_take(&fresh, &store, &head),
            Err(StoreError::Missing(_))
        ));
        let nowhere = hash_bytes(BLOB, b"nowhere");
        assert_eq!(
            get_head(&store, &nowhere),
            Err(StoreError::Missing(nowhere))
        );
        let blob = store::put_object(&store, Recipe::Fb1, BLOB, b"x").unwrap();
        assert_eq!(get_head(&store, &blob), Err(StoreError::Corrupt(blob)));
        assert_eq!(history(&store, &hash).unwrap(), vec![hash]);
    }

    #[test]
    fn heads_chain_back() {
        let store = MemoryStore::new();
        let mut log = written(1);
        let state = hash_bytes(BLOB, b"s");
        let mut previous = None;
        let mut heads = Vec::new();
        for _ in 0..5 {
            log.write("a", b"1").unwrap();
            let hash = put_head(&store, &Head::of_log(&log, state, previous)).unwrap();
            heads.push(hash);
            previous = Some(hash);
        }
        heads.reverse();
        assert_eq!(history(&store, &heads[0]).unwrap(), heads);
    }
}
