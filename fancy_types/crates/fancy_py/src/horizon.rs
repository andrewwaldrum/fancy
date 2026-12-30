//! The core's horizon functions, over Python ints and marks dicts
//! (clock -> hash str).

use std::collections::BTreeMap;

use fancy_core::horizon::{self, Marks};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// The clock history is final at, as one replica knows it.
#[pyfunction]
pub(crate) fn horizon_of(latest: u64, heard: Vec<Option<u64>>) -> u64 {
    horizon::horizon_of(latest, &heard)
}

/// The latest multiple of `every` at or before `clock`.
#[pyfunction]
pub(crate) fn snap_clock(clock: u64, every: i128) -> PyResult<u64> {
    u64::try_from(every)
        .ok()
        .and_then(|every| horizon::snap_clock(clock, every))
        .ok_or_else(|| PyValueError::new_err(format!("every must be positive, got {every}")))
}

/// The latest clock every replica marked with the same hash.
#[pyfunction]
pub(crate) fn agreed_clock(own: Marks<String>, others: Vec<BTreeMap<u64, String>>) -> Option<u64> {
    horizon::agreed_clock(&own, &others.iter().collect::<Vec<_>>())
}

/// The clocks where some replica's hash differs from ours, in order.
#[pyfunction]
pub(crate) fn diverged_clocks(own: Marks<String>, others: Vec<BTreeMap<u64, String>>) -> Vec<u64> {
    horizon::diverged_clocks(&own, &others.iter().collect::<Vec<_>>())
}
