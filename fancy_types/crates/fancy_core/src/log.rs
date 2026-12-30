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
//! replay starts, so `step_state` may change the state it is given.
//!
//! A checkpoint is taken once the steps since the last one took at least
//! as long as that one's copy did (and at least `CHECKPOINT_EVERY` steps
//! went by). So copying never costs more than stepping, whatever the size
//! of the state, and going back to a checkpoint replays about one copy's
//! worth of steps. Timing changes only when copies are made, never a state.

use std::collections::BTreeSet;
use std::time::{Duration, Instant};

use crate::change::Change;
use crate::recipe::{ByHash, Hash, Hashes};

/// The fewest applied changes between two checkpoints.
pub const CHECKPOINT_EVERY: usize = 64;

// region: rules

/// What a log needs to know about its states and changes.
pub trait Rules {
    /// Cloning shares; `snapshot_state` copies.
    type State: Clone;
    /// Where a change sorts. Ties are broken by hash.
    type Key: Ord + Clone;
    type Error;

    fn order_key(&self, change: &Change) -> Result<Self::Key, Self::Error>;
    /// The change an undo cancels; None for an ordinary change. Undos never
    /// step the state.
    fn hash_undone_by(&self, change: &Change) -> Result<Option<Hash>, Self::Error>;
    /// The state after one change. It may change `state`, which the log
    /// owns and won't use again.
    fn step_state(&self, state: Self::State, change: &Change) -> Result<Self::State, Self::Error>;
    /// A copy that later steps can't change.
    fn snapshot_state(&self, state: &Self::State) -> Result<Self::State, Self::Error>;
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
    undoes: Option<Hash>,
}

/// The cached state. Invariant: `current`, when present, is the state
/// after exactly `applied`; each checkpoint `(n, state)` is the state after
/// `applied[..n]`.
struct Cache<S> {
    applied: Vec<Hash>,
    checkpoints: Vec<(usize, S)>,
    current: Option<S>,
    /// Changes sorting after `applied`, to apply on the next read.
    pending: Vec<Hash>,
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
    entries: ByHash<Entry<R::Key>>,
    order: BTreeSet<(R::Key, Hash)>,
    retired: ByHash<u64>,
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
            entries: ByHash::default(),
            order: BTreeSet::new(),
            retired: ByHash::default(),
            undos: 0,
            cache: Cache::empty(),
        }
    }

    pub fn rules(&self) -> &R {
        &self.rules
    }

    // region: writing

    /// Records a new change from this replica, past every clock seen.
    pub fn write_change(&mut self, replica: &str, payload: &[u8]) -> Outcome<Change, R> {
        let change = Change::new(self.clock + 1, replica, payload, Vec::new());
        self.store(change.clone())?;
        Ok(change)
    }

    /// Records a new change only if the state steps with it: one whose step
    /// fails is taken back out, and the error returned, so a change that
    /// can't apply is never written. The state is brought current, so the
    /// step is the one the next read would have made, not an extra one.
    pub fn write_change_checked(&mut self, replica: &str, payload: &[u8]) -> Outcome<Change, R> {
        self.state()?;
        let clock = self.clock;
        let change = Change::new(clock + 1, replica, payload, Vec::new());
        let stepped = self
            .store(change.clone())
            .and_then(|()| self.state().map(|_| ()));
        if let Err(error) = stepped {
            self.unstore(&change.hash());
            self.clock = clock;
            return Err(error);
        }
        Ok(change)
    }

    /// Adds changes. Ones already held, retired, or at or before the base
    /// are no-ops, though the clock still moves past them.
    pub fn merge_changes(&mut self, changes: impl IntoIterator<Item = Change>) -> Outcome<(), R> {
        for change in changes {
            self.store(change)?;
        }
        Ok(())
    }

    /// Moves the clock past a clock seen elsewhere.
    pub fn see_clock(&mut self, clock: u64) {
        self.clock = self.clock.max(clock);
    }

    fn store(&mut self, change: Change) -> Outcome<(), R> {
        let hash = change.hash();
        self.see_clock(change.clock());
        if self.entries.contains_key(&hash) {
            return Ok(());
        }
        let before_base = self.base.is_some_and(|base| change.clock() <= base);
        if before_base || self.retired.contains_key(&hash) {
            self.retired.entry(hash).or_insert(change.clock());
            return Ok(());
        }
        let key = self.rules.order_key(&change)?;
        let undoes = self.rules.hash_undone_by(&change)?;
        for covered in change.covers() {
            self.retire_change(*covered, change.clock());
        }
        let sorts_last = self
            .order
            .last()
            .is_none_or(|(last, last_hash)| (&key, &hash) > (last, last_hash));
        let simple = sorts_last && undoes.is_none() && change.covers().is_empty();
        if simple && !self.cache.stale {
            self.cache.pending.push(hash);
        } else {
            self.cache.stale = true;
        }
        self.undos += usize::from(undoes.is_some());
        self.order.insert((key.clone(), hash));
        self.entries.insert(
            hash,
            Entry {
                change,
                key,
                undoes,
            },
        );
        Ok(())
    }

    /// Takes back a change just stored, as if it never was (it isn't
    /// retired: it was never written). The state is made again on the next
    /// read, from the checkpoint before.
    fn unstore(&mut self, hash: &Hash) {
        if let Some(entry) = self.entries.remove(hash) {
            self.order.remove(&(entry.key, *hash));
            self.undos -= usize::from(entry.undoes.is_some());
        }
        self.cache.stale = true;
    }

    /// Drops a change on purpose, and never takes it again. `clock` is at
    /// or after the change's own.
    pub fn retire_change(&mut self, hash: Hash, clock: u64) {
        self.retired.insert(hash, clock);
        if let Some(entry) = self.entries.remove(&hash) {
            self.order.remove(&(entry.key, hash));
            self.undos -= usize::from(entry.undoes.is_some());
            self.cache.stale = true;
        }
    }

    /// Replaces a run of changes with others that reach the same state (a
    /// squash): retires each change of `run` that isn't a replacement, at
    /// its own clock, then merges the replacements.
    pub fn replace_run(&mut self, run: &[Change], replacements: Vec<Change>) -> Outcome<(), R> {
        let kept: Hashes = replacements.iter().map(Change::hash).collect();
        for change in run {
            let hash = change.hash();
            if !kept.contains(&hash) {
                self.retire_change(hash, change.clock());
            }
        }
        self.merge_changes(replacements)
    }

    /// Starts again from a keyframe: its state is the new initial state, and
    /// every change at or before its clock is forgotten.
    pub fn rebase_onto(&mut self, clock: u64, state: &R::State) -> Outcome<(), R> {
        if let Some(base) = self.base.filter(|&base| clock < base) {
            return Err(LogError::OlderThanBase {
                keyframe: clock,
                base,
            });
        }
        let initial = self.rules.snapshot_state(state)?;
        let gone: Vec<Hash> = self
            .entries
            .values()
            .filter(|e| e.change.clock() <= clock)
            .map(|e| e.change.hash())
            .collect();
        for hash in gone {
            self.retire_change(hash, clock);
        }
        // The base rules these out by clock now: no need to keep their hashes.
        self.retired.retain(|_, retired_at| *retired_at > clock);
        self.initial = initial;
        self.base = Some(clock);
        self.see_clock(clock);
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

    pub fn get_change(&self, hash: &Hash) -> Option<&Change> {
        self.entries.get(hash).map(|entry| &entry.change)
    }

    pub fn has_change(&self, hash: &Hash) -> bool {
        self.entries.contains_key(hash)
    }

    pub fn is_retired(&self, hash: &Hash) -> bool {
        self.retired.contains_key(hash)
    }

    pub fn hashes(&self) -> impl Iterator<Item = &Hash> {
        self.entries.keys()
    }

    pub fn retired(&self) -> impl Iterator<Item = &Hash> {
        self.retired.keys()
    }

    /// The retired hashes, each with the clock it was retired at.
    pub fn retired_with_clocks(&self) -> impl Iterator<Item = (&Hash, u64)> {
        self.retired.iter().map(|(hash, clock)| (hash, *clock))
    }

    /// Every change held, in apply order.
    pub fn changes(&self) -> impl Iterator<Item = &Change> {
        self.order
            .iter()
            .map(|(_, hash)| &self.entries[hash].change)
    }

    /// The changes up to a clock, in apply order (all of them if None).
    pub fn changes_through(&self, through: Option<u64>) -> Vec<Change> {
        self.changes()
            .filter(|c| through.is_none_or(|t| c.clock() <= t))
            .cloned()
            .collect()
    }

    /// The hashes undos cancel, undos among them. An undo cancels an
    /// earlier change unless a later undo cancels it, so undoing an undo
    /// redoes the change.
    pub fn undone_hashes(&self) -> Hashes {
        self.cancelled_among(
            self.order
                .iter()
                .map(|(_, hash)| *hash)
                .collect::<Vec<_>>()
                .as_slice(),
        )
    }

    fn cancelled_among(&self, ordered: &[Hash]) -> Hashes {
        let mut found = Hashes::default();
        if self.undos == 0 {
            return found;
        }
        let mut seen = Hashes::default();
        for hash in ordered.iter().rev() {
            seen.insert(*hash);
            let target = self.entries[hash].undoes;
            if let Some(target) = target
                && !found.contains(hash)
                && !seen.contains(&target)
            {
                found.insert(target);
            }
        }
        found
    }

    /// Of some changes in apply order, the ones that step the state: no
    /// undos, and nothing an undo cancels.
    fn applied_among(&self, ordered: Vec<Hash>) -> Vec<Hash> {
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
    pub fn applied_changes(&self) -> Vec<Change> {
        let ordered = self.order.iter().map(|(_, hash)| *hash).collect();
        self.applied_among(ordered)
            .iter()
            .map(|d| self.entries[d].change.clone())
            .collect()
    }

    /// The changes up to a clock that step the state, in apply order (all
    /// of them if None): a squash's run, without its undos and what they
    /// cancel.
    pub fn applied_changes_through(&self, through: Option<u64>) -> Vec<Change> {
        let ordered = self
            .order
            .iter()
            .map(|(_, hash)| *hash)
            .filter(|d| through.is_none_or(|t| self.entries[d].change.clock() <= t))
            .collect();
        self.applied_among(ordered)
            .iter()
            .map(|d| self.entries[d].change.clone())
            .collect()
    }

    // endregion

    // region: the state

    /// The current state: the initial state with every active change.
    pub fn state(&mut self) -> Outcome<&R::State, R> {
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
            let state = self.state()?.clone();
            return Ok(self.rules.snapshot_state(&state)?);
        };
        let ordered = self
            .order
            .iter()
            .filter(|(_, d)| self.entries[d].change.clock() <= through)
            .map(|(_, d)| *d)
            .collect();
        let wanted = self.applied_among(ordered);
        let shared = common_prefix(&self.cache.applied, &wanted);
        if shared == wanted.len()
            && shared == self.cache.applied.len()
            && let Some(current) = &self.cache.current
        {
            return Ok(self.rules.snapshot_state(current)?);
        }
        let (start, state) = self.start_at(shared);
        let mut state = self.rules.snapshot_state(&state)?;
        for hash in &wanted[start..] {
            state = self.rules.step_state(state, &self.entries[hash].change)?;
        }
        Ok(state)
    }

    fn apply_pending(&mut self) -> Outcome<(), R> {
        let pending = std::mem::take(&mut self.cache.pending);
        for hash in pending {
            self.step_applied(hash)?;
        }
        Ok(())
    }

    fn rebuild(&mut self) -> Outcome<(), R> {
        let ordered = self.order.iter().map(|(_, hash)| *hash).collect();
        let wanted = self.applied_among(ordered);
        let shared = common_prefix(&self.cache.applied, &wanted);
        self.cache.checkpoints.retain(|(n, _)| *n <= shared);
        self.cache.current = None;
        self.cache.pending.clear();
        let (start, state) = self.start_at(shared);
        self.cache.applied.truncate(start);
        self.cache.current = Some(state);
        self.cache.borrowed = true;
        self.cache.stepped = Duration::ZERO;
        for hash in &wanted[start..] {
            self.step_applied(*hash)?;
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
    fn step_applied(&mut self, hash: Hash) -> Outcome<(), R> {
        let mut state = self.cache.current.take().expect("current while stepping");
        if self.cache.borrowed {
            state = match self.rules.snapshot_state(&state) {
                Ok(copy) => copy,
                Err(error) => {
                    self.cache.stale = true;
                    return Err(error.into());
                }
            };
            self.cache.borrowed = false;
        }
        let started = Instant::now();
        let stepped = self.rules.step_state(state, &self.entries[&hash].change);
        self.cache.stepped += started.elapsed();
        let state = match stepped {
            Ok(state) => state,
            Err(error) => {
                self.cache.stale = true;
                return Err(error.into());
            }
        };
        self.cache.applied.push(hash);
        let due = self.cache.since_checkpoint() >= CHECKPOINT_EVERY
            && self.cache.stepped >= self.cache.copy_cost;
        if due {
            let started = Instant::now();
            match self.rules.snapshot_state(&state) {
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

fn common_prefix(a: &[Hash], b: &[Hash]) -> usize {
    a.iter().zip(b).take_while(|(x, y)| x == y).count()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::change::ClockOrder;
    use crate::recipe::{self, BLOB};
    use std::cell::Cell;

    /// A counter: payloads are numbers to add, or "undo <hash>".
    #[derive(Default)]
    struct Counter {
        steps: Cell<usize>,
        fail_on: Option<i64>,
    }

    impl Rules for Counter {
        type State = i64;
        type Key = ClockOrder;
        type Error = String;

        fn order_key(&self, change: &Change) -> Result<ClockOrder, String> {
            Ok(ClockOrder::of_change(change))
        }

        fn hash_undone_by(&self, change: &Change) -> Result<Option<Hash>, String> {
            let text = std::str::from_utf8(change.payload()).map_err(|e| e.to_string())?;
            Ok(text.strip_prefix("undo ").map(|d| d.parse().expect("hash")))
        }

        fn step_state(&self, state: i64, change: &Change) -> Result<i64, String> {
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

        fn snapshot_state(&self, state: &i64) -> Result<i64, String> {
            Ok(*state)
        }
    }

    fn counter() -> Log<Counter> {
        Log::new(Counter::default(), 0)
    }

    fn value(log: &mut Log<Counter>) -> i64 {
        *log.state().unwrap()
    }

    #[test]
    fn a_checked_write_steps_once() {
        let mut log = counter();
        log.write_change_checked("r", b"2").unwrap();
        log.write_change_checked("r", b"3").unwrap();
        assert_eq!(log.rules().steps.get(), 2);
        assert_eq!(value(&mut log), 5);
        assert_eq!(log.rules().steps.get(), 2, "the read steps nothing more");
    }

    #[test]
    fn a_change_that_fails_is_never_written() {
        let mut log = Log::new(
            Counter {
                fail_on: Some(5),
                ..Counter::default()
            },
            0,
        );
        log.write_change_checked("r", b"1").unwrap();
        for bad in [&b"5"[..], b"not a number"] {
            assert!(log.write_change_checked("r", bad).is_err());
            assert_eq!(log.changes().count(), 1);
            assert_eq!(log.clock, 1, "the clock moves back");
            assert_eq!(value(&mut log), 1);
        }
        let next = log.write_change_checked("r", b"2").unwrap();
        assert_eq!(next.clock(), 2);
        assert_eq!(value(&mut log), 3);
    }

    #[test]
    fn a_failed_write_leaves_the_state_from_its_checkpoints() {
        let mut log = counter();
        for _ in 0..(3 * CHECKPOINT_EVERY) {
            log.write_change_checked("r", b"1").unwrap();
        }
        let held = log.changes().count();
        assert!(log.write_change_checked("r", b"x").is_err());
        assert_eq!(log.changes().count(), held);
        assert_eq!(value(&mut log), held as i64);
        assert_eq!(
            log.write_change_checked("r", b"1").unwrap().clock(),
            held as u64 + 1
        );
    }

    #[test]
    fn active_through_leaves_out_undos_and_later_changes() {
        let mut log = counter();
        let a = log.write_change("r", b"1").unwrap();
        let b = log.write_change("r", b"2").unwrap();
        log.write_change("r", format!("undo {}", b.hash()).as_bytes())
            .unwrap();
        log.write_change("r", b"4").unwrap();
        let through = log.applied_changes_through(Some(3));
        assert_eq!(through, vec![a.clone()]);
        assert_eq!(log.applied_changes_through(None).len(), 2);
        assert!(log.applied_changes_through(Some(0)).is_empty());
    }

    #[test]
    fn replace_retires_the_run_but_keeps_what_replaces_it() {
        let mut log = counter();
        let run: Vec<Change> = (0..10)
            .map(|_| log.write_change("r", b"1").unwrap())
            .collect();
        let later = log.write_change("r", b"5").unwrap();
        // It covers the run but run[3], which is kept beside it.
        let others = run.iter().map(Change::hash).filter(|d| *d != run[3].hash());
        let combined = Change::new(10, "squash", b"9", others.collect());
        log.replace_run(&run, vec![combined.clone(), run[3].clone()])
            .unwrap();
        assert_eq!(value(&mut log), 15);
        assert_eq!(log.len(), 3);
        assert!(log.has_change(&run[3].hash()) && log.has_change(&later.hash()));
        assert!(
            run.iter()
                .enumerate()
                .all(|(i, c)| i == 3 || log.is_retired(&c.hash()))
        );
        log.merge_changes(run.clone()).unwrap();
        assert_eq!(log.len(), 3, "retired changes never come back");
        log.replace_run(&[], vec![]).unwrap();
        assert_eq!(value(&mut log), 15);
    }

    #[test]
    fn writes_apply_once_each() {
        let mut log = counter();
        for _ in 0..1000 {
            log.write_change("a", b"1").unwrap();
            assert!(value(&mut log) > 0);
        }
        assert_eq!(value(&mut log), 1000);
        assert_eq!(log.rules().steps.get(), 1000);
    }

    #[test]
    fn a_late_change_replays_from_the_checkpoint_before_it() {
        let mut log = counter();
        for _ in 0..1000 {
            log.write_change("b", b"1").unwrap();
        }
        assert_eq!(value(&mut log), 1000);
        let steps = log.rules().steps.get();
        // Clock 990 from replica "a" sorts before b's change at 990.
        log.merge_changes([Change::new(990, "a", b"5", vec![])])
            .unwrap();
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
        forward.merge_changes(changes.iter().cloned()).unwrap();
        let mut backward = counter();
        for change in changes.iter().rev() {
            backward.merge_changes([change.clone()]).unwrap();
            value(&mut backward);
        }
        assert_eq!(value(&mut forward), value(&mut backward));
        let a: Vec<Hash> = forward.changes().map(Change::hash).collect();
        let b: Vec<Hash> = backward.changes().map(Change::hash).collect();
        assert_eq!(a, b);
    }

    #[test]
    fn undo_and_redo() {
        let mut log = counter();
        let five = log.write_change("a", b"5").unwrap();
        log.write_change("a", b"1").unwrap();
        assert_eq!(value(&mut log), 6);
        let undo = log
            .write_change("a", format!("undo {}", five.hash()).as_bytes())
            .unwrap();
        assert_eq!(value(&mut log), 1);
        assert_eq!(log.undone_hashes(), Hashes::from_iter([five.hash()]));
        log.write_change("a", format!("undo {}", undo.hash()).as_bytes())
            .unwrap();
        assert_eq!(value(&mut log), 6);
        assert_eq!(log.undone_hashes(), Hashes::from_iter([undo.hash()]));
    }

    #[test]
    fn an_undo_never_cancels_a_later_change() {
        let mut log = counter();
        let later = Change::new(9, "a", b"5", vec![]);
        log.merge_changes([
            Change::new(1, "a", format!("undo {}", later.hash()).as_bytes(), vec![]),
            later,
        ])
        .unwrap();
        assert_eq!(value(&mut log), 5);
    }

    #[test]
    fn duplicates_are_no_ops_and_retired_never_return() {
        let mut log = counter();
        let one = log.write_change("a", b"1").unwrap();
        log.merge_changes([one.clone(), one.clone()]).unwrap();
        assert_eq!(log.len(), 1);
        log.retire_change(one.hash(), one.clock());
        log.merge_changes([one.clone()]).unwrap();
        assert_eq!((log.len(), value(&mut log)), (0, 0));
        assert!(log.is_retired(&one.hash()));
    }

    #[test]
    fn covers_retire_what_they_replace() {
        let mut log = counter();
        let a = log.write_change("a", b"1").unwrap();
        let b = log.write_change("a", b"2").unwrap();
        log.merge_changes([Change::new(2, "squash", b"3", vec![a.hash(), b.hash()])])
            .unwrap();
        assert_eq!((log.len(), value(&mut log)), (1, 3));
        log.merge_changes([a]).unwrap();
        assert_eq!(value(&mut log), 3);
    }

    #[test]
    fn reading_with_nothing_to_step_copies_nothing() {
        struct Copies(Cell<usize>);
        impl Rules for Copies {
            type State = i64;
            type Key = ClockOrder;
            type Error = String;
            fn order_key(&self, change: &Change) -> Result<ClockOrder, String> {
                Ok(ClockOrder::of_change(change))
            }
            fn hash_undone_by(&self, _: &Change) -> Result<Option<Hash>, String> {
                Ok(None)
            }
            fn step_state(&self, state: i64, _: &Change) -> Result<i64, String> {
                Ok(state + 1)
            }
            fn snapshot_state(&self, state: &i64) -> Result<i64, String> {
                self.0.set(self.0.get() + 1);
                Ok(*state)
            }
        }
        let mut log = Log::new(Copies(Cell::new(0)), 7);
        assert_eq!(*log.state().unwrap(), 7);
        assert_eq!(log.rules().0.get(), 0);
        log.write_change("a", b"").unwrap();
        assert_eq!(*log.state().unwrap(), 8);
        assert_eq!(log.rules().0.get(), 1);
        assert_eq!(*log.state().unwrap(), 8);
        assert_eq!(log.rules().0.get(), 1);
    }

    #[test]
    fn state_through_a_clock() {
        let mut log = counter();
        for _ in 0..300 {
            log.write_change("a", b"1").unwrap();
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
            log.write_change("a", b"1").unwrap();
        }
        let state = log.state_through(Some(6)).unwrap();
        log.rebase_onto(6, &state).unwrap();
        assert_eq!((log.len(), log.base(), value(&mut log)), (4, Some(6), 10));
        log.merge_changes([Change::new(3, "z", b"100", vec![])])
            .unwrap();
        assert_eq!(value(&mut log), 10);
        assert_eq!(
            log.rebase_onto(2, &0),
            Err(LogError::OlderThanBase {
                keyframe: 2,
                base: 6
            })
        );
        assert_eq!(log.write_change("a", b"1").unwrap().clock(), 11);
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
            log.write_change("a", b"1").unwrap();
        }
        assert_eq!(value(&mut log), 100);
        let bad = log.write_change("a", b"13").unwrap();
        assert!(log.state().is_err());
        assert!(log.state().is_err());
        log.retire_change(bad.hash(), bad.clock());
        assert_eq!(value(&mut log), 100);
    }

    #[test]
    fn hashes_of_other_kinds_are_not_changes() {
        let mut log = counter();
        assert!(log.get_change(&recipe::hash_bytes(BLOB, b"")).is_none());
        log.see_clock(41);
        assert_eq!(log.write_change("a", b"1").unwrap().clock(), 42);
    }
}
