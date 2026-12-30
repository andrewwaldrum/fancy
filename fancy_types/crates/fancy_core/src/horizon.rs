//! Horizon: the clock history is final at, and the keyframe every replica
//! agrees to start again from. The reasoning is in fancy_types/horizon.py.
//!
//! A replica's marks are its keyframes below its horizon: clock -> hash
//! of the state there. Hashes are compared as given, so any `Eq` will do.

use std::collections::BTreeMap;

pub type Marks<D> = BTreeMap<u64, D>;

/// The clock history is final at, as one replica knows it: the lowest of
/// its own latest clock and each other's latest clock when it last took
/// everything that replica held; 0 while one hasn't been heard in full.
pub fn horizon_of(latest: u64, heard: &[Option<u64>]) -> u64 {
    heard
        .iter()
        .try_fold(latest, |lowest, clock| clock.map(|clock| lowest.min(clock)))
        .unwrap_or(0)
}

/// The latest multiple of `every` at or before `clock`, so replicas make
/// keyframes at the same clocks. None if `every` is 0.
pub fn snap_clock(clock: u64, every: u64) -> Option<u64> {
    (every > 0).then(|| clock - clock % every)
}

/// The latest clock every replica marked, all with the same hash.
pub fn agreed_clock<D: Eq>(own: &Marks<D>, others: &[&Marks<D>]) -> Option<u64> {
    own.iter()
        .rev()
        .find(|(clock, hash)| others.iter().all(|marks| marks.get(clock) == Some(hash)))
        .map(|(clock, _)| *clock)
}

/// The clocks where some replica's hash differs from ours, in order.
pub fn diverged_clocks<D: Eq>(own: &Marks<D>, others: &[&Marks<D>]) -> Vec<u64> {
    own.iter()
        .filter(|(clock, hash)| {
            others
                .iter()
                .any(|marks| marks.get(clock).is_some_and(|theirs| theirs != *hash))
        })
        .map(|(clock, _)| *clock)
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn marks(pairs: &[(u64, &'static str)]) -> Marks<&'static str> {
        pairs.iter().copied().collect()
    }

    #[test]
    fn horizon_is_the_lowest_heard_clock() {
        assert_eq!(horizon_of(50, &[Some(40), None]), 0);
        assert_eq!(horizon_of(50, &[Some(40), Some(60)]), 40);
        assert_eq!(horizon_of(30, &[Some(40), Some(60)]), 30);
        assert_eq!(horizon_of(7, &[]), 7);
        assert_eq!(horizon_of(u64::MAX, &[Some(u64::MAX)]), u64::MAX);
    }

    #[test]
    fn snapping() {
        assert_eq!(snap_clock(99, 40), Some(80));
        assert_eq!(snap_clock(80, 40), Some(80));
        assert_eq!(snap_clock(0, 40), Some(0));
        assert_eq!(snap_clock(u64::MAX, 1), Some(u64::MAX));
        assert_eq!(snap_clock(10, 0), None);
    }

    #[test]
    fn agreement_and_divergence() {
        let own = marks(&[(40, "x"), (80, "y")]);
        assert_eq!(
            agreed_clock(
                &own,
                &[&marks(&[(40, "x"), (80, "y")]), &marks(&[(80, "y")])]
            ),
            Some(80)
        );
        assert_eq!(agreed_clock(&marks(&[]), &[&marks(&[(40, "x")])]), None);
        assert_eq!(
            agreed_clock(&marks(&[(40, "x")]), &[&marks(&[(80, "x")])]),
            None
        );
        let others = marks(&[(40, "x"), (80, "z")]);
        assert_eq!(agreed_clock(&own, &[&others]), Some(40));
        assert_eq!(diverged_clocks(&own, &[&others]), vec![80]);
        assert_eq!(agreed_clock(&marks(&[(40, "x")]), &[]), Some(40));
        assert!(diverged_clocks(&own, &[]).is_empty());
    }
}
