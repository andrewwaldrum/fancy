//! required: the offered changes a state needs.
//!
//! The target is the state that the held changes plus every offered one
//! replay to. Each offered change, in apply order, is dropped if the target
//! is still reached without it, so the result is irredundant: no kept
//! change can be dropped alone. This greedy rule is the reference; the two
//! functions here compute it at different costs.
//!
//! `find_required` works for any rules. The changes before the one on trial are
//! decided, so their state is kept as a running state and stepped once. A
//! trial replays only what follows, beside the state with the change kept;
//! the moment the two agree they will agree to the end (steps are
//! deterministic), so the trial stops. They are compared at distances 1, 2,
//! 4, ... from the change, so a state that never converges (a counter) is
//! compared a logarithmic number of times. Worst case: a quadratic number
//! of steps, as before.
//!
//! `find_required_values` is for Value rules. Each edit has a region: its path
//! up to the first list index (a list edit may move its siblings). Edits in
//! unrelated regions (neither path a prefix of the other) act the same with
//! or without the change on trial, so a trial replays only the edits in
//! related regions, and compares only the change's region (or, for a
//! `set_in` that makes maps on its way, the topmost map it makes). A key written
//! again later costs the edits to that key between the two writes.

use std::collections::HashMap;
use std::sync::Arc;

use crate::change::Change;
use crate::log::Rules;
use crate::recipe::Hashes;
use crate::value::{self, Edit, Value};

// region: the run

/// The changes in apply order, each marked held or offered.
struct Run {
    changes: Vec<Change>,
    offered: Vec<bool>,
}

fn run_of<R: Rules>(rules: &R, held: &[Change], offered: &[Change]) -> Result<Run, R::Error> {
    let held_hashes: Hashes = held.iter().map(Change::hash).collect();
    let mut seen = Hashes::default();
    let mut keyed = Vec::new();
    for (change, is_offered) in held
        .iter()
        .map(|change| (change, false))
        .chain(offered.iter().map(|change| (change, true)))
    {
        let hash = change.hash();
        // An offered change already held is held: it's never needed.
        if !seen.insert(hash) || (is_offered && held_hashes.contains(&hash)) {
            continue;
        }
        keyed.push((rules.order_key(change)?, hash, change.clone(), is_offered));
    }
    keyed.sort_by(|a, b| (&a.0, &a.1).cmp(&(&b.0, &b.1)));
    let (changes, offered) = keyed
        .into_iter()
        .map(|(_, _, change, flag)| (change, flag))
        .unzip();
    Ok(Run { changes, offered })
}

fn replay<R: Rules>(
    rules: &R,
    initial: &R::State,
    changes: &[Change],
) -> Result<R::State, R::Error> {
    changes
        .iter()
        .try_fold(rules.snapshot_state(initial)?, |state, change| {
            rules.step_state(state, change)
        })
}

/// The run's offered changes that were kept, in apply order.
fn kept_of(run: Run, kept: &[bool]) -> Vec<Change> {
    run.changes
        .into_iter()
        .zip(run.offered)
        .zip(kept)
        .filter(|((_, offered), kept)| *offered && **kept)
        .map(|((change, _), _)| change)
        .collect()
}

/// The largest power of two strictly below `n`, or 0.
fn last_check_below(n: usize) -> usize {
    if n <= 1 {
        0
    } else {
        1 << (usize::BITS - 1 - (n - 1).leading_zeros())
    }
}

// endregion

// region: any rules

/// Says whether two states count as equal. An error is a no.
pub type Same<'a, S, E> = &'a dyn Fn(&S, &S) -> Result<bool, E>;

/// A change on trial: where it is, the state just before it, and the
/// state with it.
struct Trial<'a, S> {
    at: usize,
    running: &'a S,
    with_change: &'a S,
}

/// Whether the target is reached without the change on trial. A step that
/// fails without it means it is needed.
fn reached_without<R: Rules>(
    rules: &R,
    run: &Run,
    on_trial: Trial<'_, R::State>,
    target: &R::State,
    same: Same<'_, R::State, R::Error>,
    reaches: Same<'_, R::State, R::Error>,
) -> Result<bool, R::Error> {
    let Trial {
        at,
        running,
        with_change,
    } = on_trial;
    let after = &run.changes[at + 1..];
    let last_check = last_check_below(after.len());
    let mut trial = rules.snapshot_state(running)?;
    let mut kept = if last_check > 0 {
        Some(rules.snapshot_state(with_change)?)
    } else {
        None
    };
    for (distance, change) in (1usize..).zip(after) {
        trial = match rules.step_state(trial, change) {
            Ok(state) => state,
            Err(_) => return Ok(false),
        };
        if let Some(state) = kept.take() {
            let state = rules.step_state(state, change)?;
            if distance.is_power_of_two() && same(&trial, &state).unwrap_or(false) {
                return Ok(true);
            }
            if distance < last_check {
                kept = Some(state);
            }
        }
    }
    Ok(reaches(&trial, target).unwrap_or(false))
}

/// The offered changes needed to reach the state that `held` and all of
/// `offered` replay to, in apply order.
///
/// `same` says two states are equal, so they step alike from here on;
/// `reaches` says a trial's final state is as good as the target (a view
/// of the two may be compared, not the whole). An error in either is a
/// no.
pub fn find_required<R: Rules>(
    rules: &R,
    initial: &R::State,
    held: &[Change],
    offered: &[Change],
    same: Same<'_, R::State, R::Error>,
    reaches: Same<'_, R::State, R::Error>,
) -> Result<Vec<Change>, R::Error> {
    let run = run_of(rules, held, offered)?;
    let target = replay(rules, initial, &run.changes)?;
    let mut kept = vec![true; run.changes.len()];
    let mut running = rules.snapshot_state(initial)?;
    for at in 0..run.changes.len() {
        let change = &run.changes[at];
        let with_change = rules.step_state(rules.snapshot_state(&running)?, change)?;
        if run.offered[at]
            && reached_without(
                rules,
                &run,
                Trial {
                    at,
                    running: &running,
                    with_change: &with_change,
                },
                &target,
                same,
                reaches,
            )?
        {
            kept[at] = false;
        } else {
            running = with_change;
        }
    }
    Ok(kept_of(run, &kept))
}

// endregion

// region: Value rules

type Region = Vec<Arc<str>>;

/// The part of the state an edit reads and writes: its path up to the
/// first key that isn't a string.
fn region_of(edit: &Edit) -> Region {
    let keys: &[Value] = match edit {
        Edit::SetItem(key, _) => std::slice::from_ref(key),
        Edit::SetIn(path, _) | Edit::DeleteIn(path) => path,
        Edit::Increment(_) | Edit::Append(_) | Edit::Add(_) => &[],
    };
    keys.iter()
        .map_while(|key| match key {
            Value::Str(text) => Some(text.clone()),
            _ => None,
        })
        .collect()
}

/// The value at a path of string keys: None if it's missing, Err if the
/// way there isn't through maps.
fn node_at<'a>(state: &'a Value, path: &[Arc<str>]) -> Result<Option<&'a Value>, ()> {
    let mut here = state;
    for key in path {
        match here {
            Value::Map(entries) => match entries.get(key) {
                Some(inner) => here = inner,
                None => return Ok(None),
            },
            _ => return Err(()),
        }
    }
    Ok(Some(here))
}

/// Two states that differ only inside `region`: whether they're equal.
fn same_at(a: &Value, b: &Value, region: &[Arc<str>]) -> bool {
    match (node_at(a, region), node_at(b, region)) {
        (Ok(x), Ok(y)) => x == y,
        _ => a == b,
    }
}

/// Where each region's edits are, in apply order: those exactly at it,
/// and those at it or below.
#[derive(Default)]
struct Places {
    at: Vec<usize>,
    within: Vec<usize>,
}

/// The positions after `after`, in order, of the edits whose region is
/// related to `region`: at or below it, or at one of its ancestors.
fn related_after(places: &HashMap<Region, Places>, region: &Region, after: usize) -> Vec<usize> {
    let from = |positions: &Vec<usize>| {
        let start = positions.partition_point(|&p| p <= after);
        positions[start..].to_vec()
    };
    let mut related = places
        .get(region)
        .map(|place| from(&place.within))
        .unwrap_or_default();
    for depth in 0..region.len() {
        if let Some(place) = places.get(&region[..depth]) {
            related.extend(from(&place.at));
        }
    }
    related.sort_unstable();
    related
}

/// The region two states differ in, with and without an edit: its own,
/// or for a `set_in` that makes missing maps above it, the topmost map it
/// makes (whose ancestors are maps in both).
fn trial_region(edit: &Edit, region: &Region, state: &Value) -> Region {
    if !matches!(edit, Edit::SetIn(..)) {
        return region.clone();
    }
    let made =
        (1..region.len()).find(|&depth| !matches!(node_at(state, &region[..depth]), Ok(Some(_))));
    region[..made.unwrap_or(region.len())].to_vec()
}

/// `find_required` for rules that apply Value edits (`value::step_value`),
/// with the whole state as the target. The same result, at the cost of the
/// related edits only.
pub fn find_required_values<R: Rules<State = Value>>(
    rules: &R,
    initial: &Value,
    held: &[Change],
    offered: &[Change],
) -> Result<Vec<Change>, R::Error> {
    let run = run_of(rules, held, offered)?;
    let target = replay(rules, initial, &run.changes)?;
    let edits: Vec<Option<Edit>> = run
        .changes
        .iter()
        .map(|change| value::edit_of_payload(change.payload()).ok())
        .collect();
    let regions: Vec<Region> = edits
        .iter()
        .map(|edit| edit.as_ref().map(region_of).unwrap_or_default())
        .collect();
    let mut places: HashMap<Region, Places> = HashMap::new();
    for (position, region) in regions.iter().enumerate() {
        places.entry(region.clone()).or_default().at.push(position);
        for depth in 0..=region.len() {
            places
                .entry(region[..depth].to_vec())
                .or_default()
                .within
                .push(position);
        }
    }
    let same = |a: &Value, b: &Value| Ok(a == b);
    let mut kept = vec![true; run.changes.len()];
    let mut running = initial.clone();
    for at in 0..run.changes.len() {
        let change = &run.changes[at];
        let with_change = rules.step_state(running.clone(), change)?;
        let dropped = run.offered[at]
            && match &edits[at] {
                Some(edit) => {
                    let region = trial_region(edit, &regions[at], &running);
                    let related = related_after(&places, &region, at);
                    reached_without_in_region(
                        rules,
                        &run,
                        &related,
                        &region,
                        &running,
                        &with_change,
                    )?
                }
                None => reached_without(
                    rules,
                    &run,
                    Trial {
                        at,
                        running: &running,
                        with_change: &with_change,
                    },
                    &target,
                    &same,
                    &same,
                )?,
            };
        if dropped {
            kept[at] = false;
        } else {
            running = with_change;
        }
    }
    Ok(kept_of(run, &kept))
}

/// `reached_without`, replaying only the related edits and comparing only
/// the region: the two states differ nowhere else.
fn reached_without_in_region<R: Rules<State = Value>>(
    rules: &R,
    run: &Run,
    related: &[usize],
    region: &Region,
    running: &Value,
    with_change: &Value,
) -> Result<bool, R::Error> {
    let mut trial = running.clone();
    let mut kept = with_change.clone();
    for (distance, &position) in (1usize..).zip(related) {
        let change = &run.changes[position];
        trial = match rules.step_state(trial, change) {
            Ok(state) => state,
            Err(_) => return Ok(false),
        };
        kept = rules.step_state(kept, change)?;
        if distance.is_power_of_two() && same_at(&trial, &kept, region) {
            return Ok(true);
        }
    }
    Ok(same_at(&trial, &kept, region))
}

// endregion

#[cfg(test)]
mod tests {
    use super::*;
    use crate::change::ClockOrder;
    use crate::recipe::Hash;
    use crate::value::{ValueRules, value_of_json};

    /// The greedy rule as written: a full replay per offered change.
    fn required_by_replay<R: Rules>(
        rules: &R,
        initial: &R::State,
        held: &[Change],
        offered: &[Change],
    ) -> Vec<Change>
    where
        R::State: PartialEq,
    {
        let run = run_of(rules, held, offered).ok().unwrap();
        let target = replay(rules, initial, &run.changes).ok().unwrap();
        let mut kept = vec![true; run.changes.len()];
        for at in 0..run.changes.len() {
            if !run.offered[at] {
                continue;
            }
            kept[at] = false;
            let trial: Vec<Change> = run
                .changes
                .iter()
                .zip(&kept)
                .filter(|(_, k)| **k)
                .map(|(c, _)| c.clone())
                .collect();
            let reached = replay(rules, initial, &trial).is_ok_and(|state| state == target);
            kept[at] = !reached;
        }
        kept_of(run, &kept)
    }

    struct Sum;

    impl Rules for Sum {
        type State = i64;
        type Key = ClockOrder;
        type Error = String;

        fn order_key(&self, change: &Change) -> Result<ClockOrder, String> {
            Ok(ClockOrder::of_change(change))
        }

        fn hash_undone_by(&self, _change: &Change) -> Result<Option<Hash>, String> {
            Ok(None)
        }

        fn step_state(&self, state: i64, change: &Change) -> Result<i64, String> {
            let text = std::str::from_utf8(change.payload()).unwrap();
            if let Some(n) = text.strip_prefix('=') {
                return Ok(n.parse().unwrap());
            }
            let n: i64 = text.parse().unwrap();
            if state + n < 0 {
                Err("negative".to_string())
            } else {
                Ok(state + n)
            }
        }

        fn snapshot_state(&self, state: &i64) -> Result<i64, String> {
            Ok(*state)
        }
    }

    fn changes(payloads: &[&str]) -> Vec<Change> {
        payloads
            .iter()
            .enumerate()
            .map(|(i, p)| Change::new(i as u64 + 1, "a", p.as_bytes(), vec![]))
            .collect()
    }

    fn payloads(changes: &[Change]) -> Vec<String> {
        changes
            .iter()
            .map(|c| String::from_utf8(c.payload().to_vec()).unwrap())
            .collect()
    }

    fn by_lockstep<R: Rules>(
        rules: &R,
        initial: &R::State,
        held: &[Change],
        offered: &[Change],
    ) -> Vec<Change>
    where
        R::State: PartialEq,
    {
        let same = |a: &R::State, b: &R::State| Ok(a == b);
        find_required(rules, initial, held, offered, &same, &same)
            .ok()
            .unwrap()
    }

    #[test]
    fn overwritten_and_cancelling_changes_go() {
        let offered = changes(&["1", "=5", "2", "0", "3", "-3"]);
        let kept = by_lockstep(&Sum, &0, &[], &offered);
        assert_eq!(payloads(&kept), ["=5", "2", "3", "-3"]);
        assert_eq!(kept, required_by_replay(&Sum, &0, &[], &offered));
    }

    #[test]
    fn a_change_a_later_step_needs_stays() {
        // Without the +1, the -1 would go negative: an error, so it's needed.
        let offered = changes(&["1", "-1"]);
        assert_eq!(payloads(&by_lockstep(&Sum, &0, &[], &offered)), ["1", "-1"]);
    }

    #[test]
    fn held_changes_are_never_offered() {
        let all = changes(&["=1", "=2"]);
        let kept = by_lockstep(&Sum, &0, &all[1..], &all);
        assert!(kept.is_empty());
        assert!(by_lockstep(&Sum, &0, &[], &[]).is_empty());
    }

    #[test]
    fn random_runs_match_the_full_replay() {
        let mut seed = 12345u64;
        let mut next = |n: u64| {
            seed = seed
                .wrapping_mul(6364136223846793005)
                .wrapping_add(1442695040888963407);
            (seed >> 33) % n
        };
        for _ in 0..300 {
            let length = next(12) as usize;
            let texts: Vec<String> = (0..length)
                .map(|_| match next(4) {
                    0 => format!("={}", next(3)),
                    1 => "0".to_string(),
                    _ => format!("{}", next(5) as i64 - 2),
                })
                .collect();
            let offered = changes(&texts.iter().map(String::as_str).collect::<Vec<_>>());
            let split = next(length as u64 + 1) as usize;
            let (held, offered) = offered.split_at(split);
            if replay(&Sum, &3, &[held, offered].concat()).is_err() {
                continue;
            }
            assert_eq!(
                by_lockstep(&Sum, &3, held, offered),
                required_by_replay(&Sum, &3, held, offered),
                "{texts:?}"
            );
        }
    }

    /// A run of random edits from `initial`, each one that applies.
    fn value_run(seed: &mut u64, initial: &Value, length: usize) -> Vec<Change> {
        let mut next = |n: u64| {
            *seed = seed
                .wrapping_mul(6364136223846793005)
                .wrapping_add(1442695040888963407);
            (*seed >> 33) % n
        };
        let keys = ["a", "b", "c"];
        let mut state = initial.clone();
        let mut run = Vec::new();
        while run.len() < length {
            let path: Vec<String> = (0..1 + next(3))
                .map(|_| format!("\"{}\"", keys[next(3) as usize]))
                .collect();
            let path = path.join(",");
            let payload = match next(8) {
                0 => format!(r#"["delete_in",[{path}]]"#),
                1 => format!(r#"["set_in",[{path},0],{}]"#, next(3)),
                2 => format!(r#"["set_in",[{path}],[1,2]]"#),
                3 => format!(r#"["set_item","{}",{}]"#, keys[next(3) as usize], next(2)),
                4 => format!(r#"["set_in",[{path}],{{}}]"#),
                5 => format!(r#"["delete_in",[{path},-1]]"#),
                _ => format!(r#"["set_in",[{path}],{}]"#, next(3)),
            };
            let change = Change::new(run.len() as u64 + 1, "a", payload.as_bytes(), vec![]);
            if let Ok(after) = value::step_value(state.clone(), &change) {
                state = after;
                run.push(change);
            }
        }
        run
    }

    #[test]
    fn value_regions_match_the_full_replay() {
        let mut seed = 99;
        let initial = value_of_json(br#"{"a":{"b":1},"c":[1,2]}"#).unwrap();
        for round in 0..3000 {
            let offered = value_run(&mut seed, &initial, 1 + round % 12);
            let split = (round * 7) % (offered.len() + 1);
            let (held, offered) = offered.split_at(if round % 2 == 0 { 0 } else { split });
            let native = find_required_values(&ValueRules, &initial, held, offered).unwrap();
            let reference = required_by_replay(&ValueRules, &initial, held, offered);
            assert_eq!(
                native,
                reference,
                "{:?} {:?}",
                payloads(held),
                payloads(offered)
            );
        }
    }

    #[test]
    fn a_map_made_then_emptied_is_still_redundant() {
        // Without the first edit, "a" is made by the third: the same state.
        let offered = changes(&[
            r#"["set_in",["a","b"],1]"#,
            r#"["delete_in",["a","b"]]"#,
            r#"["set_in",["a","x"],2]"#,
        ]);
        let native = find_required_values(&ValueRules, &Value::empty_map(), &[], &offered).unwrap();
        assert_eq!(
            native,
            required_by_replay(&ValueRules, &Value::empty_map(), &[], &offered)
        );
        assert_eq!(native.len(), 1);
    }

    #[test]
    #[ignore = "performance: scripts/test_performance runs it, in release"]
    fn value_regions_find_overwrites_quickly() {
        let n = 20_000;
        let offered: Vec<Change> = (0..n)
            .map(|i| {
                let payload = format!(r#"["set_in",["k{}","x"],{}]"#, i % 100, i);
                Change::new(i as u64 + 1, "a", payload.as_bytes(), vec![])
            })
            .collect();
        let started = std::time::Instant::now();
        let kept = find_required_values(&ValueRules, &Value::empty_map(), &[], &offered).unwrap();
        assert_eq!(kept.len(), 100);
        assert!(
            started.elapsed().as_millis() < 1000,
            "{:?}",
            started.elapsed()
        );
    }
}
