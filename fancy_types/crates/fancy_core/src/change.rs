//! Change: one encoded edit, stamped with a Lamport clock and the replica
//! that wrote it, and named by its hash (computed once, when made).

use std::fmt;
use std::sync::Arc;

use crate::recipe::{self, Hash};

/// One edit, as written by one replica. Cheap to clone (shared).
#[derive(Clone)]
pub struct Change(Arc<Parts>);

struct Parts {
    clock: u64,
    replica: Box<str>,
    payload: Box<[u8]>,
    covers: Box<[Hash]>,
    hash: Hash,
}

impl Change {
    /// A change. `covers` names the changes it replaces (a squash); they
    /// are kept sorted and once each, so the hash doesn't depend on the
    /// order they were given in.
    pub fn new(clock: u64, replica: &str, payload: &[u8], mut covers: Vec<Hash>) -> Change {
        covers.sort();
        covers.dedup();
        let hash = recipe::hash_change(clock, replica, &covers, payload);
        Change(Arc::new(Parts {
            clock,
            replica: replica.into(),
            payload: payload.into(),
            covers: covers.into(),
            hash,
        }))
    }

    /// The change that replaces a run: at the run's latest clock, covering
    /// every change of it and whatever those covered (so a replica that
    /// never took an earlier squash among them drops its originals too).
    /// None for an empty run.
    pub fn combine_run(replica: &str, payload: &[u8], run: &[Change]) -> Option<Change> {
        let clock = run.iter().map(Change::clock).max()?;
        let covers = run
            .iter()
            .flat_map(|c| std::iter::once(c.hash()).chain(c.covers().iter().copied()))
            .collect();
        Some(Change::new(clock, replica, payload, covers))
    }

    /// The body a change is hashed and kept by (`recipe::encode_change_body`).
    pub fn body(&self) -> Vec<u8> {
        recipe::encode_change_body(self.clock(), self.replica(), self.covers(), self.payload())
    }

    /// The change a body stands for; None if it isn't one.
    pub fn of_body(body: &[u8]) -> Option<Change> {
        let split = body.iter().position(|&b| b == b'\n')?;
        let header = recipe::serde_value_of_json(std::str::from_utf8(&body[..split]).ok()?).ok()?;
        let [clock, replica, covers] = header.as_array()?.as_slice() else {
            return None;
        };
        let covers = covers
            .as_array()?
            .iter()
            .map(|d| d.as_str()?.parse().ok())
            .collect::<Option<Vec<Hash>>>()?;
        let change = Change::new(
            clock.as_u64()?,
            replica.as_str()?,
            &body[split + 1..],
            covers,
        );
        // Only the canonical body: a header written another way is another change.
        (change.body() == body).then_some(change)
    }

    pub fn clock(&self) -> u64 {
        self.0.clock
    }

    pub fn replica(&self) -> &str {
        &self.0.replica
    }

    pub fn payload(&self) -> &[u8] {
        &self.0.payload
    }

    pub fn covers(&self) -> &[Hash] {
        &self.0.covers
    }

    pub fn hash(&self) -> Hash {
        self.0.hash
    }
}

impl PartialEq for Change {
    fn eq(&self, other: &Self) -> bool {
        self.0.hash == other.0.hash
    }
}

impl Eq for Change {}

impl std::hash::Hash for Change {
    fn hash<H: std::hash::Hasher>(&self, state: &mut H) {
        self.0.hash.hash(state);
    }
}

impl fmt::Debug for Change {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "Change(clock={}, replica={:?}, payload={} bytes, covers={}, {})",
            self.clock(),
            self.replica(),
            self.payload().len(),
            self.covers().len(),
            self.hash()
        )
    }
}

/// The default order: by clock, then replica name. Ties beyond that are
/// broken by hash wherever changes are sorted.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct ClockOrder {
    pub clock: u64,
    pub replica: Box<str>,
}

impl ClockOrder {
    pub fn of_change(change: &Change) -> ClockOrder {
        ClockOrder {
            clock: change.clock(),
            replica: change.replica().into(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::recipe::{BLOB, hash_bytes};

    #[test]
    fn hash_is_the_change_recipe() {
        let change = Change::new(3, "alice", b"x", vec![]);
        assert_eq!(change.hash(), recipe::hash_change(3, "alice", &[], b"x"));
    }

    #[test]
    fn combining_covers_the_run_and_what_it_covered() {
        assert!(Change::combine_run("squash", b"", &[]).is_none());
        let old = Change::new(1, "a", b"x", vec![]);
        let squash = Change::combine_run("squash", b"1", std::slice::from_ref(&old)).unwrap();
        let late = Change::new(7, "b", b"y", vec![]);
        let again = Change::combine_run("squash", b"2", &[late.clone(), squash.clone()]).unwrap();
        assert_eq!(again.clock(), 7);
        assert_eq!(again.covers().len(), 3);
        for hash in [old.hash(), squash.hash(), late.hash()] {
            assert!(again.covers().contains(&hash));
        }
        let reversed = Change::combine_run("squash", b"2", &[squash, late]).unwrap();
        assert_eq!(again, reversed, "the run's order doesn't matter");
    }

    #[test]
    fn a_body_round_trips() {
        let cover = hash_bytes(BLOB, b"c");
        for change in [
            Change::new(0, "", b"", vec![]),
            Change::new(u64::MAX, "é\n", b"\n\0{}", vec![cover]),
        ] {
            assert_eq!(Change::of_body(&change.body()), Some(change.clone()));
            assert_eq!(
                recipe::hash_of_body(recipe::Recipe::Fb1, recipe::CHANGE, &change.body()),
                change.hash()
            );
        }
        for bad in [
            &b""[..],
            b"no newline",
            b"[1,\"a\"]\nx",
            b"[1, \"a\", []]\nx",
            b"[-1,\"a\",[]]\n",
            b"[1,\"a\",[\"x\"]]\n",
        ] {
            assert_eq!(
                Change::of_body(bad),
                None,
                "{:?}",
                String::from_utf8_lossy(bad)
            );
        }
    }

    #[test]
    fn covers_are_sorted_and_once_each() {
        let a = hash_bytes(BLOB, b"a");
        let b = hash_bytes(BLOB, b"b");
        let one = Change::new(2, "squash", b"", vec![b, a, b]);
        let two = Change::new(2, "squash", b"", vec![a, b]);
        assert_eq!(one, two);
        assert_eq!(one.covers().len(), 2);
        assert!(one.covers()[0] < one.covers()[1]);
    }

    #[test]
    fn every_field_moves_the_hash() {
        let cover = hash_bytes(BLOB, b"");
        let hashes: std::collections::HashSet<Hash> = [
            Change::new(1, "a", b"x", vec![]),
            Change::new(2, "a", b"x", vec![]),
            Change::new(1, "b", b"x", vec![]),
            Change::new(1, "a", b"y", vec![]),
            Change::new(1, "a", b"x", vec![cover]),
        ]
        .iter()
        .map(Change::hash)
        .collect();
        assert_eq!(hashes.len(), 5);
    }
}
