//! Change: one encoded edit, stamped with a Lamport clock and the replica
//! that wrote it, and named by its digest (computed once, when made).

use std::fmt;
use std::sync::Arc;

use crate::recipe::{self, Digest};

/// One edit, as written by one replica. Cheap to clone (shared).
#[derive(Clone)]
pub struct Change(Arc<Parts>);

struct Parts {
    clock: u64,
    replica: Box<str>,
    payload: Box<[u8]>,
    covers: Box<[Digest]>,
    digest: Digest,
}

impl Change {
    /// A change. `covers` names the changes it replaces (a squash); they
    /// are kept sorted and once each, so the digest doesn't depend on the
    /// order they were given in.
    pub fn new(clock: u64, replica: &str, payload: &[u8], mut covers: Vec<Digest>) -> Change {
        covers.sort();
        covers.dedup();
        let digest = recipe::hash_change(clock, replica, &covers, payload);
        Change(Arc::new(Parts {
            clock,
            replica: replica.into(),
            payload: payload.into(),
            covers: covers.into(),
            digest,
        }))
    }

    /// The change that replaces a run: at the run's latest clock, covering
    /// every change of it and whatever those covered (so a replica that
    /// never took an earlier squash among them drops its originals too).
    /// None for an empty run.
    pub fn combining(replica: &str, payload: &[u8], run: &[Change]) -> Option<Change> {
        let clock = run.iter().map(Change::clock).max()?;
        let covers = run
            .iter()
            .flat_map(|c| std::iter::once(c.digest()).chain(c.covers().iter().copied()))
            .collect();
        Some(Change::new(clock, replica, payload, covers))
    }

    /// The body a change is hashed and kept by (`recipe::change_body`).
    pub fn body(&self) -> Vec<u8> {
        recipe::change_body(self.clock(), self.replica(), self.covers(), self.payload())
    }

    /// The change a body stands for; None if it isn't one.
    pub fn of_body(body: &[u8]) -> Option<Change> {
        let split = body.iter().position(|&b| b == b'\n')?;
        let header = recipe::value_of_json(std::str::from_utf8(&body[..split]).ok()?).ok()?;
        let [clock, replica, covers] = header.as_array()?.as_slice() else {
            return None;
        };
        let covers = covers
            .as_array()?
            .iter()
            .map(|d| d.as_str()?.parse().ok())
            .collect::<Option<Vec<Digest>>>()?;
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

    pub fn covers(&self) -> &[Digest] {
        &self.0.covers
    }

    pub fn digest(&self) -> Digest {
        self.0.digest
    }
}

impl PartialEq for Change {
    fn eq(&self, other: &Self) -> bool {
        self.0.digest == other.0.digest
    }
}

impl Eq for Change {}

impl std::hash::Hash for Change {
    fn hash<H: std::hash::Hasher>(&self, state: &mut H) {
        self.0.digest.hash(state);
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
            self.digest()
        )
    }
}

/// The default order: by clock, then replica name. Ties beyond that are
/// broken by digest wherever changes are sorted.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct ClockOrder {
    pub clock: u64,
    pub replica: Box<str>,
}

impl ClockOrder {
    pub fn of(change: &Change) -> ClockOrder {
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
    fn digest_is_the_change_recipe() {
        let change = Change::new(3, "alice", b"x", vec![]);
        assert_eq!(change.digest(), recipe::hash_change(3, "alice", &[], b"x"));
    }

    #[test]
    fn combining_covers_the_run_and_what_it_covered() {
        assert!(Change::combining("squash", b"", &[]).is_none());
        let old = Change::new(1, "a", b"x", vec![]);
        let squash = Change::combining("squash", b"1", std::slice::from_ref(&old)).unwrap();
        let late = Change::new(7, "b", b"y", vec![]);
        let again = Change::combining("squash", b"2", &[late.clone(), squash.clone()]).unwrap();
        assert_eq!(again.clock(), 7);
        assert_eq!(again.covers().len(), 3);
        for digest in [old.digest(), squash.digest(), late.digest()] {
            assert!(again.covers().contains(&digest));
        }
        let reversed = Change::combining("squash", b"2", &[squash, late]).unwrap();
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
                recipe::digest_of(recipe::Recipe::Fb1, recipe::CHANGE, &change.body()),
                change.digest()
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
    fn every_field_moves_the_digest() {
        let cover = hash_bytes(BLOB, b"");
        let digests: std::collections::HashSet<Digest> = [
            Change::new(1, "a", b"x", vec![]),
            Change::new(2, "a", b"x", vec![]),
            Change::new(1, "b", b"x", vec![]),
            Change::new(1, "a", b"y", vec![]),
            Change::new(1, "a", b"x", vec![cover]),
        ]
        .iter()
        .map(Change::digest)
        .collect();
        assert_eq!(digests.len(), 5);
    }
}
