//! fancy_types._core.Log: the core's Log over Python states, with Python
//! functions as its rules.

use std::cell::RefCell;
use std::cmp::Ordering;

use fancy_core::change::{Change, ClockOrder};
use fancy_core::log::{Log, LogError, Rules};
use fancy_core::recipe::{self, Hash, Kind};
use fancy_core::required::find_required;
use fancy_core::rest::{RestError, StateCodec};
use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PySet;
use pyo3::{PyTraverseError, PyVisit};

use crate::change::PyChange;
use fancy_core::store::SharedStore;

// region: sort keys

thread_local! {
    /// The first error a Python sort key raised while being compared.
    /// `Ord` can't fail, so it's kept here and raised once the call ends.
    static KEY_ERROR: RefCell<Option<PyErr>> = const { RefCell::new(None) };
}

pub(crate) fn raise_key_error() -> PyResult<()> {
    match KEY_ERROR.with(|slot| slot.borrow_mut().take()) {
        Some(error) => Err(error),
        None => Ok(()),
    }
}

/// Where a change sorts: by clock and replica, natively, or by a key
/// a Python function returned, compared as Python compares.
#[derive(Clone)]
pub enum Key {
    Clock(ClockOrder),
    Python(Py<PyAny>),
}

impl Ord for Key {
    fn cmp(&self, other: &Self) -> Ordering {
        match (self, other) {
            (Key::Clock(a), Key::Clock(b)) => a.cmp(b),
            (Key::Python(a), Key::Python(b)) => Python::attach(|py| {
                a.bind(py).compare(b.bind(py)).unwrap_or_else(|error| {
                    KEY_ERROR.with(|slot| slot.borrow_mut().get_or_insert(error).clone_ref(py));
                    Ordering::Equal
                })
            }),
            (Key::Clock(_), Key::Python(_)) => Ordering::Less,
            (Key::Python(_), Key::Clock(_)) => Ordering::Greater,
        }
    }
}

impl PartialOrd for Key {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl PartialEq for Key {
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other) == Ordering::Equal
    }
}

impl Eq for Key {}

// endregion

// region: rules

pub struct PyRules {
    key: Option<Py<PyAny>>,
    undoes: Option<Py<PyAny>>,
    step: Py<PyAny>,
    snapshot: Py<PyAny>,
}

impl Rules for PyRules {
    type State = Py<PyAny>;
    type Key = Key;
    type Error = PyErr;

    fn order_key(&self, change: &Change) -> PyResult<Key> {
        match &self.key {
            None => Ok(Key::Clock(ClockOrder::of_change(change))),
            Some(key) => Python::attach(|py| {
                Ok(Key::Python(key.call1(py, (PyChange::of(change.clone()),))?))
            }),
        }
    }

    fn hash_undone_by(&self, change: &Change) -> PyResult<Option<Hash>> {
        let Some(undoes) = &self.undoes else {
            return Ok(None);
        };
        Python::attach(|py| {
            let target = undoes.call1(py, (PyChange::of(change.clone()),))?;
            if target.is_none(py) {
                return Ok(None);
            }
            let text: String = target.extract(py)?;
            // An undo of something that isn't a hash is still an undo; it
            // just can't cancel anything.
            Ok(Some(text.parse().unwrap_or_else(|_| {
                recipe::hash_bytes(Kind::new("undo-target").expect("kind"), text.as_bytes())
            })))
        })
    }

    fn step_state(&self, state: Py<PyAny>, change: &Change) -> PyResult<Py<PyAny>> {
        Python::attach(|py| self.step.call1(py, (state, PyChange::of(change.clone()))))
    }

    fn snapshot_state(&self, state: &Py<PyAny>) -> PyResult<Py<PyAny>> {
        Python::attach(|py| self.snapshot.call1(py, (state,)))
    }
}

pub(crate) fn py_error(error: LogError<PyErr>) -> PyErr {
    match error {
        LogError::Rule(error) => error,
        LogError::OlderThanBase { keyframe, base } => PyValueError::new_err(format!(
            "keyframe at {keyframe} is older than the base at {base}"
        )),
    }
}

/// Raises a rule's error, or else a sort key's.
pub(crate) fn done<T>(result: Result<T, LogError<PyErr>>) -> PyResult<T> {
    let value = result.map_err(py_error);
    let key_error = raise_key_error();
    let value = value?;
    key_error?;
    Ok(value)
}

// endregion

// region: at rest

/// A `StateCodec` from Python (anything with `to_json(state)` and
/// `of_json(json)`), or None for states that are JSON already.
pub(crate) struct PyCodec(pub(crate) Option<Py<PyAny>>);

impl StateCodec<PyRules> for PyCodec {
    fn to_json(&self, state: &Py<PyAny>) -> PyResult<serde_json::Value> {
        Python::attach(|py| match &self.0 {
            None => crate::json_of(state.bind(py), 0),
            Some(codec) => crate::json_of(codec.call_method1(py, "to_json", (state,))?.bind(py), 0),
        })
    }

    fn of_json(&self, json: &serde_json::Value) -> PyResult<Py<PyAny>> {
        Python::attach(|py| {
            let value = crate::domains::py_of_json(py, json)?;
            match &self.0 {
                None => Ok(value.unbind()),
                Some(codec) => codec.call_method1(py, "of_json", (value,)),
            }
        })
    }
}

/// Raises what went wrong at rest as Python would: a store's error as the
/// store's, a rule's or codec's as itself.
pub(crate) fn rest_done<T>(result: Result<T, RestError<PyErr>>) -> PyResult<T> {
    match result {
        Ok(value) => Ok(value),
        Err(RestError::Store(error)) => crate::store::done(Err(error)),
        Err(RestError::Log(error)) => done(Err(error)),
        Err(RestError::OtherInitial { head }) => Err(PyValueError::new_err(format!(
            "head {head} started from another initial state than this log"
        ))),
    }
}

// endregion

// region: required

/// The changes in an iterable of Changes.
pub(crate) fn changes_from(changes: &Bound<'_, PyAny>) -> PyResult<Vec<Change>> {
    changes
        .try_iter()?
        .map(|change| Ok(change?.cast::<PyChange>()?.get().inner.clone()))
        .collect()
}

/// Python's `==`.
fn same_in_python(a: &Py<PyAny>, b: &Py<PyAny>) -> PyResult<bool> {
    Python::attach(|py| a.bind(py).eq(b.bind(py)))
}

/// `find_required` over Python states. With a view, a trial reaches the target
/// when `view(trial) == view(target)`.
fn required_in_python(
    rules: &PyRules,
    initial: &Py<PyAny>,
    held: &[Change],
    offered: &[Change],
    view: Option<Py<PyAny>>,
) -> PyResult<Vec<PyChange>> {
    let target_view: RefCell<Option<Py<PyAny>>> = RefCell::new(None);
    let reaches = |trial: &Py<PyAny>, target: &Py<PyAny>| -> PyResult<bool> {
        let Some(view) = &view else {
            return same_in_python(trial, target);
        };
        Python::attach(|py| {
            if target_view.borrow().is_none() {
                *target_view.borrow_mut() = Some(view.call1(py, (target,))?);
            }
            let seen = view.call1(py, (trial,))?;
            seen.bind(py)
                .eq(target_view.borrow().as_ref().expect("viewed").bind(py))
        })
    };
    let kept = find_required(rules, initial, held, offered, &same_in_python, &reaches);
    let key_error = raise_key_error();
    let kept = kept?;
    key_error?;
    Ok(changes_of(kept))
}

/// The offered changes needed to reach the state that `held` and all of
/// `offered` replay to, in apply order (see fancy_types.change.required).
///
/// Args:
///     initial: The state to start from. It is copied, never changed.
///     held, offered: Changes.
///     step: `step(state, change) -> state`. It may change `state`.
///     key: `key(change) -> sort key`; None sorts by (clock, replica).
///     view: `view(state)`, the part that must match; None: all of it.
#[pyfunction]
#[pyo3(name = "find_required", signature = (initial, held, offered, step, key = None, view = None))]
pub(crate) fn required_changes(
    py: Python<'_>,
    initial: Py<PyAny>,
    held: &Bound<'_, PyAny>,
    offered: &Bound<'_, PyAny>,
    step: Py<PyAny>,
    key: Option<Py<PyAny>>,
    view: Option<Py<PyAny>>,
) -> PyResult<Vec<PyChange>> {
    let snapshot = py.import("copy")?.getattr("deepcopy")?.unbind();
    let rules = PyRules {
        key,
        undoes: None,
        step,
        snapshot,
    };
    required_in_python(
        &rules,
        &initial,
        &changes_from(held)?,
        &changes_from(offered)?,
        view,
    )
}

// endregion

/// A replica's log of changes over a Python state.
///
/// Args:
///     initial: The state before any change. Kept as given: copy it first.
///     step: `step(state, change) -> state`. It may change `state`.
///     snapshot: `snapshot(state) -> copy`, a copy later steps can't change.
///     key: `key(change) -> sort key`; None sorts by (clock, replica).
///     undoes: `undoes(change) -> hash | None`; None: no undos.
#[pyclass(name = "Log", module = "fancy_types._core")]
pub struct PyLog {
    log: Log<PyRules>,
    /// Where each change taken is put as well, if anywhere.
    through: Option<SharedStore>,
}

/// Puts the changes of some just taken that the log holds into the
/// write-through store, if there is one.
pub(crate) fn put_through<R: fancy_core::log::Rules>(
    through: &Option<SharedStore>,
    log: &Log<R>,
    changes: &[Change],
) -> PyResult<()> {
    let Some(store) = through else {
        return Ok(());
    };
    for change in changes.iter().filter(|c| log.has_change(&c.hash())) {
        fancy_core::store::put_change(store.as_ref(), change)
            .map_err(crate::store::py_store_error)?;
    }
    Ok(())
}

pub(crate) fn changes_of(changes: impl IntoIterator<Item = Change>) -> Vec<PyChange> {
    changes.into_iter().map(PyChange::of).collect()
}

pub(crate) fn set_of<'py>(
    py: Python<'py>,
    hashes: impl Iterator<Item = Hash>,
) -> PyResult<Bound<'py, PySet>> {
    PySet::new(py, hashes.map(|hash| hash.to_string()))
}

/// A log class's methods for writing and reading changes, which every log
/// shares, then the class's own methods (`$own`), in one `#[pymethods]`.
/// Each class has `log` and a `changed(&mut self)` called after a write.
macro_rules! log_methods {
    ($class:ty, { $($own:tt)* }) => {
        #[pymethods]
        impl $class {
            // region: writing

            fn write_change(&mut self, replica: &str, payload: &[u8]) -> PyResult<PyChange> {
                let written = done(self.log.write_change(replica, payload));
                self.changed();
                let written = written?;
                crate::log::put_through(&self.through, &self.log, std::slice::from_ref(&written))?;
                Ok(PyChange::of(written))
            }

            fn merge_changes(&mut self, changes: &Bound<'_, PyAny>) -> PyResult<()> {
                let mut taken = Vec::new();
                for change in changes.try_iter()? {
                    taken.push(change?.cast::<PyChange>()?.get().inner.clone());
                }
                let merged = done(self.log.merge_changes(taken.iter().cloned()));
                self.changed();
                merged?;
                crate::log::put_through(&self.through, &self.log, &taken)
            }

            fn see_clock(&mut self, clock: u64) {
                self.log.see_clock(clock);
            }

            /// Moves the clock past some changes, kept or not.
            fn see_changes(&mut self, changes: &Bound<'_, PyAny>) -> PyResult<()> {
                let mut latest = 0;
                for change in changes.try_iter()? {
                    latest = latest.max(change?.cast::<PyChange>()?.get().inner.clock());
                }
                self.log.see_clock(latest);
                Ok(())
            }

            /// Retires each of `run` that isn't a replacement, then merges
            /// the replacements: a squash, in one call.
            fn replace_run(&mut self, run: &Bound<'_, PyAny>, replacements: &Bound<'_, PyAny>) -> PyResult<()> {
                let run = changes_from(run)?;
                let replacements = changes_from(replacements)?;
                let replaced = done(self.log.replace_run(&run, replacements.clone()));
                self.changed();
                replaced?;
                crate::log::put_through(&self.through, &self.log, &replacements)
            }

            fn retire_change(&mut self, hash: &str, clock: u64) -> PyResult<()> {
                if let Ok(hash) = hash.parse() {
                    self.log.retire_change(hash, clock);
                }
                self.changed();
                raise_key_error()
            }

            // endregion

            // region: at rest

            /// Puts every change held into `store`, and each one taken from
            /// now on (written, merged or squashed in); None stops.
            fn write_through(&mut self, py: Python<'_>, store: Option<&Bound<'_, PyAny>>) -> PyResult<()> {
                self.through = store.map(crate::store::store_of).transpose()?;
                if let Some(store) = &self.through {
                    let log = &self.log;
                    crate::store::done(py.detach(|| fancy_core::rest::put_log_changes(log, store.as_ref())))?;
                }
                Ok(())
            }

            // The rules (and a codec) may be Python, so these stay attached.

            /// Takes what a head in `store` holds that this log lacks (see
            /// `fancy_core::rest::take_head`). Returns how many changes it took.
            #[pyo3(signature = (store, head, codec = None))]
            fn take_head(&mut self, store: &Bound<'_, PyAny>, head: &str, codec: Option<Py<PyAny>>) -> PyResult<usize> {
                let store = crate::store::store_of(store)?;
                let hash = crate::hash_of_text(head)?;
                let codec = crate::log::PyCodec(codec);
                let log = &mut self.log;
                let taken = crate::log::rest_done(fancy_core::rest::take_head(log, store.as_ref(), &codec, &hash));
                self.changed();
                let taken = taken?;
                crate::log::put_through(&self.through, &self.log, &taken)?;
                Ok(taken.len())
            }

            /// Takes what the head a ref names holds (see `take_head`). Returns
            /// the head's hash, or None if the ref isn't there.
            #[pyo3(signature = (store, refs, name, codec = None))]
            fn load_log(&mut self, store: &Bound<'_, PyAny>, refs: &Bound<'_, PyAny>, name: &str, codec: Option<Py<PyAny>>) -> PyResult<Option<String>> {
                let (store, refs, name) = crate::store::home_of(store, refs, name)?;
                let codec = crate::log::PyCodec(codec);
                let log = &mut self.log;
                let loaded = crate::log::rest_done(fancy_core::rest::load_log(log, store.as_ref(), refs.as_ref(), &name, &codec));
                self.changed();
                let Some(loaded) = loaded? else {
                    return Ok(None);
                };
                crate::log::put_through(&self.through, &self.log, &loaded.taken)?;
                Ok(Some(loaded.head.to_string()))
            }

            /// Puts this log at rest under a ref (see
            /// `fancy_core::rest::save_log`). Returns the head's hash.
            #[pyo3(signature = (store, refs, name, codec = None))]
            fn save_log(&mut self, store: &Bound<'_, PyAny>, refs: &Bound<'_, PyAny>, name: &str, codec: Option<Py<PyAny>>) -> PyResult<String> {
                let (store, refs, name) = crate::store::home_of(store, refs, name)?;
                let codec = crate::log::PyCodec(codec);
                let log = &mut self.log;
                let saved = crate::log::rest_done(fancy_core::rest::save_log(log, store.as_ref(), refs.as_ref(), &name, &codec));
                self.changed();
                let saved = saved?;
                crate::log::put_through(&self.through, &self.log, &saved.taken)?;
                Ok(saved.head.to_string())
            }

            /// Folds history through a clock into a keyframe, and saves
            /// (see `fancy_core::rest::settle_log`). Returns the head's hash.
            #[pyo3(signature = (store, refs, name, through, codec = None))]
            fn settle_log(&mut self, store: &Bound<'_, PyAny>, refs: &Bound<'_, PyAny>, name: &str, through: u64, codec: Option<Py<PyAny>>) -> PyResult<String> {
                let (store, refs, name) = crate::store::home_of(store, refs, name)?;
                let codec = crate::log::PyCodec(codec);
                let log = &mut self.log;
                let saved = crate::log::rest_done(fancy_core::rest::settle_log(log, store.as_ref(), refs.as_ref(), &name, through, &codec));
                self.changed();
                let saved = saved?;
                crate::log::put_through(&self.through, &self.log, &saved.taken)?;
                Ok(saved.head.to_string())
            }

            // endregion

            // region: reading

            #[getter]
            fn clock(&self) -> u64 {
                self.log.clock()
            }

            #[getter]
            fn base(&self) -> Option<u64> {
                self.log.base()
            }

            fn __len__(&self) -> usize {
                self.log.len()
            }

            fn has_change(&self, hash: &str) -> bool {
                hash.parse().is_ok_and(|hash| self.log.has_change(&hash))
            }

            fn changes(&self) -> Vec<PyChange> {
                changes_of(self.log.changes().cloned())
            }

            #[pyo3(signature = (through = None))]
            fn changes_through(&self, through: Option<u64>) -> Vec<PyChange> {
                changes_of(self.log.changes_through(through))
            }

            fn applied_changes_through(&self, through: Option<u64>) -> Vec<PyChange> {
                changes_of(self.log.applied_changes_through(through))
            }

            fn applied_changes(&self) -> Vec<PyChange> {
                changes_of(self.log.applied_changes())
            }

            fn undone_hashes<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PySet>> {
                set_of(py, self.log.undone_hashes().into_iter())
            }

            fn hashes<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PySet>> {
                set_of(py, self.log.hashes().copied())
            }

            fn retired<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PySet>> {
                set_of(py, self.log.retired().copied())
            }

            /// The offered hashes this log neither holds nor retired.
            fn missing_hashes<'py>(
                &self,
                py: Python<'py>,
                offered: &Bound<'py, PyAny>,
            ) -> PyResult<Bound<'py, PySet>> {
                let missing = PySet::empty(py)?;
                for text in offered.try_iter()? {
                    let text = text?;
                    let known = text
                        .extract::<&str>()?
                        .parse::<Hash>()
                        .is_ok_and(|hash| self.log.has_change(&hash) || self.log.is_retired(&hash));
                    if !known {
                        missing.add(text)?;
                    }
                }
                Ok(missing)
            }

            /// The offered changes this log neither holds nor retired: what
            /// a pull takes, compared by hash without making strings.
            fn lacking_changes<'py>(&self, offered: &Bound<'py, PyAny>) -> PyResult<Vec<Bound<'py, PyChange>>> {
                let mut found = Vec::new();
                for change in offered.try_iter()? {
                    let change = change?.cast_into::<PyChange>()?;
                    let hash = change.get().inner.hash();
                    if !self.log.has_change(&hash) && !self.log.is_retired(&hash) {
                        found.push(change);
                    }
                }
                Ok(found)
            }

            /// The changes another core log holds that this one neither holds
            /// nor retired, compared natively: only those become Python
            /// objects.
            fn lacking_changes_from(&self, other: &Bound<'_, PyAny>) -> PyResult<Vec<PyChange>> {
                $crate::log::with_changes(other, |theirs| {
                    theirs
                        .filter(|change| {
                            let hash = change.hash();
                            !self.log.has_change(&hash) && !self.log.is_retired(&hash)
                        })
                        .cloned()
                        .map(PyChange::of)
                        .collect()
                })
            }

            /// The changes for some hashes. Raises KeyError for one not held.
            fn get_changes(&self, hashes: &Bound<'_, PyAny>) -> PyResult<Vec<PyChange>> {
                let mut found = Vec::new();
                for text in hashes.try_iter()? {
                    let text = text?;
                    let change = text
                        .extract::<&str>()?
                        .parse::<Hash>()
                        .ok()
                        .and_then(|hash| self.log.get_change(&hash));
                    match change {
                        Some(change) => found.push(PyChange::of(change.clone())),
                        None => return Err(PyKeyError::new_err(text.unbind())),
                    }
                }
                Ok(found)
            }

            // endregion

            $($own)*
        }
    };
}

pub(crate) use log_methods;

/// Calls `f` with the changes a core log (a Log or a ValueLog) holds.
pub(crate) fn with_changes<T>(
    log: &Bound<'_, PyAny>,
    f: impl FnOnce(&mut dyn Iterator<Item = &Change>) -> T,
) -> PyResult<T> {
    if let Ok(log) = log.cast::<PyLog>() {
        return Ok(f(&mut log.borrow().log.changes()));
    }
    let log = log.cast::<crate::value::PyValueLog>()?;
    let held = log.borrow();
    Ok(f(&mut held.log.changes()))
}

log_methods!(PyLog, {
    #[new]
    #[pyo3(signature = (initial, step, snapshot, key = None, undoes = None))]
    fn new(
        initial: Py<PyAny>,
        step: Py<PyAny>,
        snapshot: Py<PyAny>,
        key: Option<Py<PyAny>>,
        undoes: Option<Py<PyAny>>,
    ) -> Self {
        PyLog {
            log: Log::new(
                PyRules {
                    key,
                    undoes,
                    step,
                    snapshot,
                },
                initial,
            ),
            through: None,
        }
    }

    fn rebase_onto(&mut self, clock: u64, state: Py<PyAny>) -> PyResult<()> {
        done(self.log.rebase_onto(clock, &state))
    }

    /// The state before every change held. Shared: don't change it.
    #[getter]
    fn initial(&self, py: Python<'_>) -> Py<PyAny> {
        self.log.initial().clone_ref(py)
    }

    /// The current state. Shared: don't change it (copy it to keep it).
    fn current_state(&mut self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        done(self.log.state()).map(|state| state.clone_ref(py))
    }

    /// The state made by the changes up to a clock (all if None), a copy.
    #[pyo3(signature = (through = None))]
    fn state_through(&mut self, through: Option<u64>) -> PyResult<Py<PyAny>> {
        done(self.log.state_through(through))
    }

    /// The offered changes needed to reach the state this log's initial
    /// state, `held` and all of `offered` replay to; `held` is every
    /// change held if None.
    #[pyo3(signature = (offered, held = None))]
    fn find_required(
        &self,
        offered: &Bound<'_, PyAny>,
        held: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<Vec<PyChange>> {
        let held = match held {
            Some(held) => changes_from(held)?,
            None => self.log.changes().cloned().collect(),
        };
        let offered = changes_from(offered)?;
        required_in_python(self.log.rules(), self.log.initial(), &held, &offered, None)
    }

    // region: garbage collection

    /// The rules usually hold the Versioned that holds this log, so the
    /// collector must see them to break the cycle.
    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        let rules = self.log.rules();
        visit.call(&rules.step)?;
        visit.call(&rules.snapshot)?;
        visit.call(&rules.key)?;
        visit.call(&rules.undoes)?;
        visit.call(self.log.initial())?;
        Ok(())
    }

    fn __clear__(&mut self) {
        Python::attach(|py| {
            let rules = PyRules {
                key: None,
                undoes: None,
                step: py.None(),
                snapshot: py.None(),
            };
            self.log = Log::new(rules, py.None());
        });
    }

    // endregion
});

impl PyLog {
    fn changed(&mut self) {}
}
