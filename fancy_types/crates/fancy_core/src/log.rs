//! Log: a replica's changes over a state, and the state they make.
//!
//! The rules of a log are four functions (`Rules`): where a change sorts,
//! which change it undoes, how it steps a state, and how a state is copied.
//! The log keeps its changes in apply order, and the current state cached
//! with checkpoints:
//!
//! - a change that sorts after every other one is applied to the cached
//!   state on the next read, nothing more;
//! - any other change (one arriving late, an undo, a retirement) makes the
//!   log find the first place the applied changes differ, go back to the
//!   checkpoint before it, and replay from there.
//!
//! States are copied (`Rules::snapshot`) only for checkpoints and when a
//! replay starts, so `step` may change the state it is given.
//!
//! A checkpoint is taken once the steps since the last one took at least
//! as long as that one's copy did (and at least `CHECKPOINT_EVERY` steps
//! went by). So copying never costs more than stepping, whatever the size
//! of the state, and going back to a checkpoint replays about one copy's
//! worth of steps. Timing changes only when copies are made, never a state.

use std::collections::BTreeSet;
use std::time::{Duration, Instant};

use crate::change::Change;
use crate::recipe::{Digest, DigestMap, DigestSet};

/// The fewest applied changes between two checkpoints.
pub const CHECKPOINT_EVERY: usize = 64;

// region: rules

/// What a log needs to know about its states and changes.
pub trait Rules {
    /// Cloning shares; `snapshot` copies.
    type State: Clone;
    /// Where a change sorts. Ties are broken by digest.
    type Key: Ord + Clone;
    type Error;

    fn key(&self, change: &Change) -> Result<Self::Key, Self::Error>;
    /// The change an undo cancels; None for an ordinary change. Undos never
    /// step the state.
    fn undoes(&self, change: &Change) -> Result<Option<Digest>, Self::Error>;
    /// The state after one change. It may change `state`, which the log
    /// owns and won't use again.
    fn step(&self, state: Self::State, change: &Change) -> Result<Self::State, Self::Error>;
    /// A copy that later steps can't change.
    fn snapshot(&self, state: &Self::State) -> Result<Self::State, Self::Error>;
}

// endregion

// region: errors

#[derive(Debug, PartialEq, Eq)]
pub enum LogError<E> {
    /// A rule failed.
    Rule(E),
    /// A keyframe older than the base.
    OlderThanBase { keyframe: u64, base: u64 },
}

impl<E> From<E> for LogError<E> {
    fn from(error: E) -> Self {
        LogError::Rule(error)
    }
}

// endregion

struct Entry<K> {
    change: Change,
    key: K,
    undoes: Option<Digest>,
}

/// The cached state. Invariant: `current`, when present, is the state
/// after exactly `applied`; each checkpoint `(n, state)` is the state after
/// `applied[..n]`.
struct Cache<S> {
    applied: Vec<Digest>,
    checkpoints: Vec<(usize, S)>,
    current: Option<S>,
    /// Changes sorting after `applied`, to apply on the next read.
    pending: Vec<Digest>,
    /// The changes held differ from `applied` + `pending` in some other way.
    stale: bool,
    /// Time spent stepping since the last checkpoint.
    stepped: Duration,
    /// How long the last checkpoint's copy took.
    copy_cost: Duration,
    /// `current` is shared with a checkpoint or the initial state, so it
    /// is copied before its first step.
    borrowed: bool,
}

impl<S> Cache<S> {
    fn empty() -> Self {
        Cache {
            applied: Vec::new(),
            checkpoints: Vec::new(),
            current: None,
            pending: Vec::new(),
            stale: true,
            stepped: Duration::ZERO,
            copy_cost: Duration::ZERO,
            borrowed: false,
        }
    }

    fn since_checkpoint(&self) -> usize {
        self.applied.len() - self.checkpoints.last().map_or(0, |(n, _)| *n)
    }
}

pub struct Log<R: Rules> {
    rules: R,
    initial: R::State,
    base: Option<u64>,
    clock: u64,
    entries: DigestMap<Entry<R::Key>>,
    order: BTreeSet<(R::Key, Digest)>,
    retired: DigestMap<u64>,
    undos: usize,
    cache: Cache<R::State>,
}

type Outcome<T, R> = Result<T, LogError<<R as Rules>::Error>>;

impl<R: Rules> Log<R> {
    pub fn new(rules: R, initial: R::State) -> Self {
        Log {
            rules,
            initial,
            base: None,
            clock: 0,
            entries: DigestMap::default(),
            order: BTreeSet::new(),
            retired: DigestMap::default(),
            undos: 0,
            cache: Cache::empty(),
        }
    }

    pub fn rules(&self) -> &R {
        &self.rules
    }

    // region: writing

    /// Records a new change from this replica, past every clock seen.
    pub fn write(&mut self, replica: &str, payload: &[u8]) -> Outcome<Change, R> {
        let change = Change::new(self.clock + 1, replica, payload, Vec::new());
        self.store(change.clone())?;
        Ok(change)
    }

    /// Adds changes. Ones already held, retired, or at or before the base
    /// are no-ops, though the clock still moves past them.
    pub fn merge(&mut self, changes: impl IntoIterator<Item = Change>) -> Outcome<(), R> {
        for change in changes {
            self.store(change)?;
        }
        Ok(())
    }

    /// Moves the clock past a clock seen elsewhere.
    pub fn see(&mut self, clock: u64) {
        self.clock = self.clock.max(clock);
    }

    fn store(&mut self, change: Change) -> Outcome<(), R> {
        let digest = change.digest();
        self.see(change.clock());
        if self.entries.contains_key(&digest) {
            return Ok(());
        }
        let before_base = self.base.is_some_and(|base| change.clock() <= base);
        if before_base || self.retired.contains_key(&digest) {
            self.retired.entry(digest).or_insert(change.clock());
            return Ok(());
        }
        let key = self.rules.key(&change)?;
        let undoes = self.rules.undoes(&change)?;
        for covered in change.covers() {
            self.retire(*covered, change.clock());
        }
        let sorts_last = self
            .order
            .last()
            .is_none_or(|(last, last_digest)| (&key, &digest) > (last, last_digest));
        let simple = sorts_last && undoes.is_none() && change.covers().is_empty();
        if simple && !self.cache.stale {
            self.cache.pending.push(digest);
        } else {
            self.cache.stale = true;
        }
        self.undos += usize::from(undoes.is_some());
        self.order.insert((key.clone(), digest));
        self.entries.insert(
            digest,
            Entry {
                change,
                key,
                undoes,
            },
        );
        Ok(())
    }

    /// Drops a change on purpose, and never takes it again. `clock` is at
    /// or after the change's own.
    pub fn retire(&mut self, digest: Digest, clock: u64) {
        self.retired.insert(digest, clock);
        if let Some(entry) = self.entries.remove(&digest) {
            self.order.remove(&(entry.key, digest));
            self.undos -= usize::from(entry.undoes.is_some());
            self.cache.stale = true;
        }
    }

    /// Replaces a run of changes with others that reach the same state (a
    /// squash): retires each change of `run` that isn't a replacement, at
    /// its own clock, then merges the replacements.
    pub fn replace(&mut self, run: &[Change], replacements: Vec<Change>) -> Outcome<(), R> {
        let kept: DigestSet = replacements.iter().map(Change::digest).collect();
        for change in run {
            let digest = change.digest();
            if !kept.contains(&digest) {
                self.retire(digest, change.clock());
            }
        }
        self.merge(replacements)
    }

    /// Starts again from a keyframe: its state is the new initial state, and
    /// every change at or before its clock is forgotten.
    pub fn rebase(&mut self, clock: u64, state: &R::State) -> Outcome<(), R> {
        if let Some(base) = self.base.filter(|&base| clock < base) {
            return Err(LogError::OlderThanBase {
                keyframe: clock,
                base,
            });
        }
        let initial = self.rules.snapshot(state)?;
        let gone: Vec<Digest> = self
            .entries
            .values()
            .filter(|e| e.change.clock() <= clock)
            .map(|e| e.change.digest())
            .collect();
        for digest in gone {
            self.retire(digest, clock);
        }
        // The base rules these out by clock now: no need to keep their digests.
        self.retired.retain(|_, retired_at| *retired_at > clock);
        self.initial = initial;
        self.base = Some(clock);
        self.see(clock);
        self.cache = Cache::empty();
        Ok(())
    }

    // endregion

    // region: reading changes

    pub fn clock(&self) -> u64 {
        self.clock
    }

    pub fn base(&self) -> Option<u64> {
        self.base
    }

    /// The state before every change held (a keyframe's, after a rebase).
    pub fn initial(&self) -> &R::State {
        &self.initial
    }

    pub fn len(&self) -> usize {
        self.entries.len()
    }

    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    pub fn get(&self, digest: &Digest) -> Option<&Change> {
        self.entries.get(digest).map(|entry| &entry.change)
    }

    pub fn holds(&self, digest: &Digest) -> bool {
        self.entries.contains_key(digest)
    }

    pub fn is_retired(&self, digest: &Digest) -> bool {
        self.retired.contains_key(digest)
    }

    pub fn digests(&self) -> impl Iterator<Item = &Digest> {
        self.entries.keys()
    }

    pub fn retired(&self) -> impl Iterator<Item = &Digest> {
        self.retired.keys()
    }

    /// The retired digests, each with the clock it was retired at.
    pub fn retired_at(&self) -> impl Iterator<Item = (&Digest, u64)> {
        self.retired.iter().map(|(digest, clock)| (digest, *clock))
    }

    /// Every change held, in apply order.
    pub fn changes(&self) -> impl Iterator<Item = &Change> {
        self.order
            .iter()
            .map(|(_, digest)| &self.entries[digest].change)
    }

    /// The changes up to a clock, in apply order (all of them if None).
    pub fn changes_through(&self, through: Option<u64>) -> Vec<Change> {
        self.changes()
            .filter(|c| through.is_none_or(|t| c.clock() <= t))
            .cloned()
            .collect()
    }

    /// The digests undos cancel, undos among them. An undo cancels an
    /// earlier change unless a later undo cancels it, so undoing an undo
    /// redoes the change.
    pub fn undone(&self) -> DigestSet {
        self.cancelled_among(
            self.order
                .iter()
                .map(|(_, digest)| *digest)
                .collect::<Vec<_>>()
                .as_slice(),
        )
    }

    fn cancelled_among(&self, ordered: &[Digest]) -> DigestSet {
        let mut found = DigestSet::default();
        if self.undos == 0 {
            return found;
        }
        let mut seen = DigestSet::default();
        for digest in ordered.iter().rev() {
            seen.insert(*digest);
            let target = self.entries[digest].undoes;
            if let Some(target) = target
                && !found.contains(digest)
                && !seen.contains(&target)
            {
                found.insert(target);
            }
        }
        found
    }

    /// Of some changes in apply order, the ones that step the state: no
    /// undos, and nothing an undo cancels.
    fn active_among(&self, ordered: Vec<Digest>) -> Vec<Digest> {
        if self.undos == 0 {
            return ordered;
        }
        let gone = self.cancelled_among(&ordered);
        ordered
            .into_iter()
            .filter(|d| !gone.contains(d) && self.entries[d].undoes.is_none())
            .collect()
    }

    /// The changes that step the state, in apply order.
    pub fn active(&self) -> Vec<Change> {
        let ordered = self.order.iter().map(|(_, digest)| *digest).collect();
        self.active_among(ordered)
            .iter()
            .map(|d| self.entries[d].change.clone())
            .collect()
    }

    /// The changes up to a clock that step the state, in apply order (all
    /// of them if None): a squash's run, without its undos and what they
    /// cancel.
    pub fn active_through(&self, through: Option<u64>) -> Vec<Change> {
        let ordered = self
            .order
            .iter()
            .map(|(_, digest)| *digest)
            .filter(|d| through.is_none_or(|t| self.entries[d].change.clock() <= t))
            .collect();
        self.active_among(ordered)
            .iter()
            .map(|d| self.entries[d].change.clone())
            .collect()
    }

    // endregion

    // region: the state

    /// The current state: the initial state with every active change.
    pub fn value(&mut self) -> Outcome<&R::State, R> {
        if self.cache.stale || self.cache.current.is_none() {
            self.rebuild()?;
        } else {
            self.apply_pending()?;
        }
        Ok(self.cache.current.as_ref().expect("rebuilt"))
    }

    /// The state made by the changes up to a clock (the current state if
    /// None), as a copy. The cache is used but not changed.
    pub fn state_through(&mut self, through: Option<u64>) -> Outcome<R::State, R> {
        let Some(through) = through else {
            let state = self.value()?.clone();
            return Ok(self.rules.snapshot(&state)?);
        };
        let ordered = self
            .order
            .iter()
            .filter(|(_, d)| self.entries[d].change.clock() <= through)
            .map(|(_, d)| *d)
            .collect();
        let wanted = self.active_among(ordered);
        let shared = common_prefix(&self.cache.applied, &wanted);
        if shared == wanted.len()
            && shared == self.cache.applied.len()
            && let Some(current) = &self.cache.current
        {
            return Ok(self.rules.snapshot(current)?);
        }
        let (start, state) = self.start_at(shared);
        let mut state = self.rules.snapshot(&state)?;
        for digest in &wanted[start..] {
            state = self.rules.step(state, &self.entries[digest].change)?;
        }
        Ok(state)
    }

    fn apply_pending(&mut self) -> Outcome<(), R> {
        let pending = std::mem::take(&mut self.cache.pending);
        for digest in pending {
            self.step_applied(digest)?;
        }
        Ok(())
    }

    fn rebuild(&mut self) -> Outcome<(), R> {
        let ordered = self.order.iter().map(|(_, digest)| *digest).collect();
        let wanted = self.active_among(ordered);
        let shared = common_prefix(&self.cache.applied, &wanted);
        self.cache.checkpoints.retain(|(n, _)| *n <= shared);
        self.cache.current = None;
        self.cache.pending.clear();
        let (start, state) = self.start_at(shared);
        self.cache.applied.truncate(start);
        self.cache.current = Some(state);
        self.cache.borrowed = true;
        self.cache.stepped = Duration::ZERO;
        for digest in &wanted[start..] {
            self.step_applied(*digest)?;
        }
        self.cache.stale = false;
        Ok(())
    }

    /// The latest checkpoint at or before `n` applied changes, or the
    /// initial state: shared, so copy it before stepping it.
    fn start_at(&self, n: usize) -> (usize, R::State) {
        match self.cache.checkpoints.iter().rev().find(|(at, _)| *at <= n) {
            Some((at, state)) => (*at, state.clone()),
            None => (0, self.initial.clone()),
        }
    }

    /// Steps the current state by one change, and checkpoints when due.
    /// On failure the cache is stale (the current state is gone).
    fn step_applied(&mut self, digest: Digest) -> Outcome<(), R> {
        let mut state = self.cache.current.take().expect("current while stepping");
        if self.cache.borrowed {
            state = match self.rules.snapshot(&state) {
                Ok(copy) => copy,
                Err(error) => {
                    self.cache.stale = true;
                    return Err(error.into());
                }
            };
            self.cache.borrowed = false;
        }
        let started = Instant::now();
        let stepped = self.rules.step(state, &self.entries[&digest].change);
        self.cache.stepped += started.elapsed();
        let state = match stepped {
            Ok(state) => state,
            Err(error) => {
                self.cache.stale = true;
                return Err(error.into());
            }
        };
        self.cache.applied.push(digest);
        let due = self.cache.since_checkpoint() >= CHECKPOINT_EVERY
            && self.cache.stepped >= self.cache.copy_cost;
        if due {
            let started = Instant::now();
            match self.rules.snapshot(&state) {
                Ok(copy) => self
                    .cache
                    .checkpoints
                    .push((self.cache.applied.len(), copy)),
                Err(error) => {
                    self.cache.stale = true;
                    return Err(error.into());
                }
            }
            self.cache.copy_cost = started.elapsed();
            self.cache.stepped = Duration::ZERO;
        }
        self.cache.current = Some(state);
        Ok(())
    }

    // endregion
}

fn common_prefix(a: &[Digest], b: &[Digest]) -> usize {
    a.iter().zip(b).take_while(|(x, y)| x == y).count()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::change::ClockOrder;
    use crate::recipe::{self, BLOB};
    use std::cell::Cell;

    /// A counter: payloads are numbers to add, or "undo <digest>".
    #[derive(Default)]
    struct Counter {
        steps: Cell<usize>,
        fail_on: Option<i64>,
    }

    impl Rules for Counter {
        type State = i64;
        type Key = ClockOrder;
        type Error = String;

        fn key(&self, change: &Change) -> Result<ClockOrder, String> {
            Ok(ClockOrder::of(change))
        }

        fn undoes(&self, change: &Change) -> Result<Option<Digest>, String> {
            let text = std::str::from_utf8(change.payload()).map_err(|e| e.to_string())?;
            Ok(text
                .strip_prefix("undo ")
                .map(|d| d.parse().expect("digest")))
        }

        fn step(&self, state: i64, change: &Change) -> Result<i64, String> {
            self.steps.set(self.steps.get() + 1);
            let n: i64 = std::str::from_utf8(change.payload())
                .unwrap()
                .parse()
                .map_err(|_| "nan".to_string())?;
            if Some(n) == self.fail_on {
                return Err(format!("fails on {n}"));
            }
            Ok(state + n)
        }

        fn snapshot(&self, state: &i64) -> Result<i64, String> {
            Ok(*state)
        }
    }

    fn counter() -> Log<Counter> {
        Log::new(Counter::default(), 0)
    }

    fn value(log: &mut Log<Counter>) -> i64 {
        *log.value().unwrap()
    }

    #[test]
    fn active_through_leaves_out_undos_and_later_changes() {
        let mut log = counter();
        let a = log.write("r", b"1").unwrap();
        let b = log.write("r", b"2").unwrap();
        log.write("r", format!("undo {}", b.digest()).as_bytes())
            .unwrap();
        log.write("r", b"4").unwrap();
        let through = log.active_through(Some(3));
        assert_eq!(through, vec![a.clone()]);
        assert_eq!(log.active_through(None).len(), 2);
        assert!(log.active_through(Some(0)).is_empty());
    }

    #[test]
    fn replace_retires_the_run_but_keeps_what_replaces_it() {
        let mut log = counter();
        let run: Vec<Change> = (0..10).map(|_| log.write("r", b"1").unwrap()).collect();
        let later = log.write("r", b"5").unwrap();
        // It covers the run but run[3], which is kept beside it.
        let others = run
            .iter()
            .map(Change::digest)
            .filter(|d| *d != run[3].digest());
        let combined = Change::new(10, "squash", b"9", others.collect());
        log.replace(&run, vec![combined.clone(), run[3].clone()])
            .unwrap();
        assert_eq!(value(&mut log), 15);
        assert_eq!(log.len(), 3);
        assert!(log.holds(&run[3].digest()) && log.holds(&later.digest()));
        assert!(
            run.iter()
                .enumerate()
                .all(|(i, c)| i == 3 || log.is_retired(&c.digest()))
        );
        log.merge(run.clone()).unwrap();
        assert_eq!(log.len(), 3, "retired changes never come back");
        log.replace(&[], vec![]).unwrap();
        assert_eq!(value(&mut log), 15);
    }

    #[test]
    fn writes_apply_once_each() {
        let mut log = counter();
        for _ in 0..1000 {
            log.write("a", b"1").unwrap();
            assert!(value(&mut log) > 0);
        }
        assert_eq!(value(&mut log), 1000);
        assert_eq!(log.rules().steps.get(), 1000);
    }

    #[test]
    fn a_late_change_replays_from_the_checkpoint_before_it() {
        let mut log = counter();
        for _ in 0..1000 {
            log.write("b", b"1").unwrap();
        }
        assert_eq!(value(&mut log), 1000);
        let steps = log.rules().steps.get();
        // Clock 990 from replica "a" sorts before b's change at 990.
        log.merge([Change::new(990, "a", b"5", vec![])]).unwrap();
        assert_eq!(value(&mut log), 1005);
        let replayed = log.rules().steps.get() - steps;
        assert!(replayed <= CHECKPOINT_EVERY + 11, "replayed {replayed}");
    }

    #[test]
    fn arrival_order_does_not_matter() {
        let changes: Vec<Change> = (1..=200)
            .map(|i| {
                Change::new(
                    i % 37,
                    &format!("r{}", i % 5),
                    format!("{i}").as_bytes(),
                    vec![],
                )
            })
            .collect();
        let mut forward = counter();
        forward.merge(changes.iter().cloned()).unwrap();
        let mut backward = counter();
        for change in changes.iter().rev() {
            backward.merge([change.clone()]).unwrap();
            value(&mut backward);
        }
        assert_eq!(value(&mut forward), value(&mut backward));
        let a: Vec<Digest> = forward.changes().map(Change::digest).collect();
        let b: Vec<Digest> = backward.changes().map(Change::digest).collect();
        assert_eq!(a, b);
    }

    #[test]
    fn undo_and_redo() {
        let mut log = counter();
        let five = log.write("a", b"5").unwrap();
        log.write("a", b"1").unwrap();
        assert_eq!(value(&mut log), 6);
        let undo = log
            .write("a", format!("undo {}", five.digest()).as_bytes())
            .unwrap();
        assert_eq!(value(&mut log), 1);
        assert_eq!(log.undone(), DigestSet::from_iter([five.digest()]));
        log.write("a", format!("undo {}", undo.digest()).as_bytes())
            .unwrap();
        assert_eq!(value(&mut log), 6);
        assert_eq!(log.undone(), DigestSet::from_iter([undo.digest()]));
    }

    #[test]
    fn an_undo_never_cancels_a_later_change() {
        let mut log = counter();
        let later = Change::new(9, "a", b"5", vec![]);
        log.merge([
            Change::new(
                1,
                "a",
                format!("undo {}", later.digest()).as_bytes(),
                vec![],
            ),
            later,
        ])
        .unwrap();
        assert_eq!(value(&mut log), 5);
    }

    #[test]
    fn duplicates_are_no_ops_and_retired_never_return() {
        let mut log = counter();
        let one = log.write("a", b"1").unwrap();
        log.merge([one.clone(), one.clone()]).unwrap();
        assert_eq!(log.len(), 1);
        log.retire(one.digest(), one.clock());
        log.merge([one.clone()]).unwrap();
        assert_eq!((log.len(), value(&mut log)), (0, 0));
        assert!(log.is_retired(&one.digest()));
    }

    #[test]
    fn covers_retire_what_they_replace() {
        let mut log = counter();
        let a = log.write("a", b"1").unwrap();
        let b = log.write("a", b"2").unwrap();
        log.merge([Change::new(2, "squash", b"3", vec![a.digest(), b.digest()])])
            .unwrap();
        assert_eq!((log.len(), value(&mut log)), (1, 3));
        log.merge([a]).unwrap();
        assert_eq!(value(&mut log), 3);
    }

    #[test]
    fn reading_with_nothing_to_step_copies_nothing() {
        struct Copies(Cell<usize>);
        impl Rules for Copies {
            type State = i64;
            type Key = ClockOrder;
            type Error = String;
            fn key(&self, change: &Change) -> Result<ClockOrder, String> {
                Ok(ClockOrder::of(change))
            }
            fn undoes(&self, _: &Change) -> Result<Option<Digest>, String> {
                Ok(None)
            }
            fn step(&self, state: i64, _: &Change) -> Result<i64, String> {
                Ok(state + 1)
            }
            fn snapshot(&self, state: &i64) -> Result<i64, String> {
                self.0.set(self.0.get() + 1);
                Ok(*state)
            }
        }
        let mut log = Log::new(Copies(Cell::new(0)), 7);
        assert_eq!(*log.value().unwrap(), 7);
        assert_eq!(log.rules().0.get(), 0);
        log.write("a", b"").unwrap();
        assert_eq!(*log.value().unwrap(), 8);
        assert_eq!(log.rules().0.get(), 1);
        assert_eq!(*log.value().unwrap(), 8);
        assert_eq!(log.rules().0.get(), 1);
    }

    #[test]
    fn state_through_a_clock() {
        let mut log = counter();
        for _ in 0..300 {
            log.write("a", b"1").unwrap();
        }
        assert_eq!(log.state_through(Some(100)).unwrap(), 100);
        assert_eq!(log.state_through(Some(0)).unwrap(), 0);
        assert_eq!(log.state_through(None).unwrap(), 300);
        assert_eq!(log.state_through(Some(10_000)).unwrap(), 300);
    }

    #[test]
    fn rebase_forgets_through_its_clock() {
        let mut log = counter();
        for _ in 0..10 {
            log.write("a", b"1").unwrap();
        }
        let state = log.state_through(Some(6)).unwrap();
        log.rebase(6, &state).unwrap();
        assert_eq!((log.len(), log.base(), value(&mut log)), (4, Some(6), 10));
        log.merge([Change::new(3, "z", b"100", vec![])]).unwrap();
        assert_eq!(value(&mut log), 10);
        assert_eq!(
            log.rebase(2, &0),
            Err(LogError::OlderThanBase {
                keyframe: 2,
                base: 6
            })
        );
        assert_eq!(log.write("a", b"1").unwrap().clock(), 11);
    }

    #[test]
    fn a_failing_step_fails_the_read_and_recovers() {
        let mut log = Log::new(
            Counter {
                fail_on: Some(13),
                ..Counter::default()
            },
            0,
        );
        for _ in 0..100 {
            log.write("a", b"1").unwrap();
        }
        assert_eq!(value(&mut log), 100);
        let bad = log.write("a", b"13").unwrap();
        assert!(log.value().is_err());
        assert!(log.value().is_err());
        log.retire(bad.digest(), bad.clock());
        assert_eq!(value(&mut log), 100);
    }

    #[test]
    fn digests_of_other_kinds_are_not_changes() {
        let mut log = counter();
        assert!(log.get(&recipe::hash_bytes(BLOB, b"")).is_none());
        log.see(41);
        assert_eq!(log.write("a", b"1").unwrap().clock(), 42);
    }
}
