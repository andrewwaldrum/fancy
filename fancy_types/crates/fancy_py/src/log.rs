//! fancy_types._core.Log: the core's Log over Python states, with Python
//! functions as its rules.

use std::cell::RefCell;
use std::cmp::Ordering;

use fancy_core::change::{Change, ClockOrder};
use fancy_core::log::{Log, LogError, Rules};
use fancy_core::recipe::{self, Digest, Kind};
use fancy_core::required::required as required_by_trial;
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

    fn key(&self, change: &Change) -> PyResult<Key> {
        match &self.key {
            None => Ok(Key::Clock(ClockOrder::of(change))),
            Some(key) => Python::attach(|py| {
                Ok(Key::Python(key.call1(py, (PyChange::of(change.clone()),))?))
            }),
        }
    }

    fn undoes(&self, change: &Change) -> PyResult<Option<Digest>> {
        let Some(undoes) = &self.undoes else {
            return Ok(None);
        };
        Python::attach(|py| {
            let target = undoes.call1(py, (PyChange::of(change.clone()),))?;
            if target.is_none(py) {
                return Ok(None);
            }
            let text: String = target.extract(py)?;
            // An undo of something that isn't a digest is still an undo; it
            // just can't cancel anything.
            Ok(Some(text.parse().unwrap_or_else(|_| {
                recipe::hash_bytes(Kind::new("undo-target").expect("kind"), text.as_bytes())
            })))
        })
    }

    fn step(&self, state: Py<PyAny>, change: &Change) -> PyResult<Py<PyAny>> {
        Python::attach(|py| self.step.call1(py, (state, PyChange::of(change.clone()))))
    }

    fn snapshot(&self, state: &Py<PyAny>) -> PyResult<Py<PyAny>> {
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

/// `required` over Python states. With a view, a trial reaches the target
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
    let kept = required_by_trial(rules, initial, held, offered, &same_in_python, &reaches);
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
#[pyo3(name = "required", signature = (initial, held, offered, step, key = None, view = None))]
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
///     undoes: `undoes(change) -> digest | None`; None: no undos.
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
    for change in changes.iter().filter(|c| log.holds(&c.digest())) {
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
    digests: impl Iterator<Item = Digest>,
) -> PyResult<Bound<'py, PySet>> {
    PySet::new(py, digests.map(|digest| digest.to_string()))
}

/// A log class's methods for writing and reading changes, which every log
/// shares, then the class's own methods (`$own`), in one `#[pymethods]`.
/// Each class has `log` and a `changed(&mut self)` called after a write.
macro_rules! log_methods {
    ($class:ty, { $($own:tt)* }) => {
        #[pymethods]
        impl $class {
            // region: writing

            fn write(&mut self, replica: &str, payload: &[u8]) -> PyResult<PyChange> {
                let written = done(self.log.write(replica, payload));
                self.changed();
                let written = written?;
                crate::log::put_through(&self.through, &self.log, std::slice::from_ref(&written))?;
                Ok(PyChange::of(written))
            }

            fn merge(&mut self, changes: &Bound<'_, PyAny>) -> PyResult<()> {
                let mut taken = Vec::new();
                for change in changes.try_iter()? {
                    taken.push(change?.cast::<PyChange>()?.get().inner.clone());
                }
                let merged = done(self.log.merge(taken.iter().cloned()));
                self.changed();
                merged?;
                crate::log::put_through(&self.through, &self.log, &taken)
            }

            fn see(&mut self, clock: u64) {
                self.log.see(clock);
            }

            /// Moves the clock past some changes, kept or not.
            fn see_changes(&mut self, changes: &Bound<'_, PyAny>) -> PyResult<()> {
                let mut latest = 0;
                for change in changes.try_iter()? {
                    latest = latest.max(change?.cast::<PyChange>()?.get().inner.clock());
                }
                self.log.see(latest);
                Ok(())
            }

            /// Retires each of `run` that isn't a replacement, then merges
            /// the replacements: a squash, in one call.
            fn replace(&mut self, run: &Bound<'_, PyAny>, replacements: &Bound<'_, PyAny>) -> PyResult<()> {
                let run = changes_from(run)?;
                let replacements = changes_from(replacements)?;
                let replaced = done(self.log.replace(&run, replacements.clone()));
                self.changed();
                replaced?;
                crate::log::put_through(&self.through, &self.log, &replacements)
            }

            fn retire(&mut self, digest: &str, clock: u64) -> PyResult<()> {
                if let Ok(digest) = digest.parse() {
                    self.log.retire(digest, clock);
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
                    crate::store::done(py.detach(|| fancy_core::rest::put_changes(log, store.as_ref())))?;
                }
                Ok(())
            }

            /// Puts every change held and this log's head into `store`: the
            /// head starts from the log-state at `state` and replaced
            /// `previous`. Returns the head's digest.
            #[pyo3(signature = (store, state, previous))]
            fn save(&self, py: Python<'_>, store: &Bound<'_, PyAny>, state: &str, previous: Option<&str>) -> PyResult<String> {
                let store = crate::store::store_of(store)?;
                let state = crate::digest_of_text(state)?;
                let previous = previous.map(crate::digest_of_text).transpose()?;
                let log = &self.log;
                let saved = py.detach(|| {
                    if self.through.as_ref().is_none_or(|t| !std::sync::Arc::ptr_eq(t, &store)) {
                        fancy_core::rest::put_changes(log, store.as_ref())?;
                    }
                    let head = fancy_core::rest::Head::of_log(log, state, previous);
                    fancy_core::rest::put_head(store.as_ref(), &head)
                });
                crate::store::done(saved).map(|d| d.to_string())
            }

            /// The digest this log's head would have, without putting it.
            #[pyo3(signature = (state, previous))]
            fn head_digest(&self, state: &str, previous: Option<&str>) -> PyResult<String> {
                let state = crate::digest_of_text(state)?;
                let previous = previous.map(crate::digest_of_text).transpose()?;
                let head = fancy_core::rest::Head::of_log(&self.log, state, previous);
                Ok(fancy_core::rest::head_digest(&head).to_string())
            }

            /// Takes what a head in `store` holds that this log lacks: its
            /// changes after this log's base (read from the store), what it
            /// retired, and its clock. Start from the head's state first
            /// (rebase), if it's newer.
            fn take_head(&mut self, py: Python<'_>, store: &Bound<'_, PyAny>, head: &str) -> PyResult<usize> {
                let store = crate::store::store_of(store)?;
                let digest = crate::digest_of_text(head)?;
                let log = &self.log;
                let (head, taken) = crate::store::done(py.detach(|| {
                    let head = fancy_core::rest::get_head(store.as_ref(), &digest)?;
                    let taken = fancy_core::rest::changes_to_take(log, store.as_ref(), &head)?;
                    Ok((head, taken))
                }))?;
                let count = taken.len();
                for (retired, clock) in &head.retired {
                    self.log.retire(*retired, *clock);
                }
                let merged = done(self.log.merge(taken.iter().cloned()));
                self.log.see(head.clock);
                self.changed();
                merged?;
                crate::log::put_through(&self.through, &self.log, &taken)?;
                Ok(count)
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

            fn holds(&self, digest: &str) -> bool {
                digest.parse().is_ok_and(|digest| self.log.holds(&digest))
            }

            fn changes(&self) -> Vec<PyChange> {
                changes_of(self.log.changes().cloned())
            }

            #[pyo3(signature = (through = None))]
            fn changes_through(&self, through: Option<u64>) -> Vec<PyChange> {
                changes_of(self.log.changes_through(through))
            }

            fn active_through(&self, through: Option<u64>) -> Vec<PyChange> {
                changes_of(self.log.active_through(through))
            }

            fn active(&self) -> Vec<PyChange> {
                changes_of(self.log.active())
            }

            fn undone<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PySet>> {
                set_of(py, self.log.undone().into_iter())
            }

            fn hashes<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PySet>> {
                set_of(py, self.log.digests().copied())
            }

            fn retired<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PySet>> {
                set_of(py, self.log.retired().copied())
            }

            /// The offered digests this log neither holds nor retired.
            fn missing<'py>(
                &self,
                py: Python<'py>,
                offered: &Bound<'py, PyAny>,
            ) -> PyResult<Bound<'py, PySet>> {
                let missing = PySet::empty(py)?;
                for text in offered.try_iter()? {
                    let text = text?;
                    let known = text
                        .extract::<&str>()?
                        .parse::<Digest>()
                        .is_ok_and(|digest| self.log.holds(&digest) || self.log.is_retired(&digest));
                    if !known {
                        missing.add(text)?;
                    }
                }
                Ok(missing)
            }

            /// The offered changes this log neither holds nor retired: what
            /// a pull takes, compared by digest without making strings.
            fn lacking<'py>(&self, offered: &Bound<'py, PyAny>) -> PyResult<Vec<Bound<'py, PyChange>>> {
                let mut found = Vec::new();
                for change in offered.try_iter()? {
                    let change = change?.cast_into::<PyChange>()?;
                    let digest = change.get().inner.digest();
                    if !self.log.holds(&digest) && !self.log.is_retired(&digest) {
                        found.push(change);
                    }
                }
                Ok(found)
            }

            /// The changes another core log holds that this one neither holds
            /// nor retired, compared natively: only those become Python
            /// objects.
            fn lacking_from(&self, other: &Bound<'_, PyAny>) -> PyResult<Vec<PyChange>> {
                $crate::log::with_changes(other, |theirs| {
                    theirs
                        .filter(|change| {
                            let digest = change.digest();
                            !self.log.holds(&digest) && !self.log.is_retired(&digest)
                        })
                        .cloned()
                        .map(PyChange::of)
                        .collect()
                })
            }

            /// The changes for some digests. Raises KeyError for one not held.
            fn get(&self, digests: &Bound<'_, PyAny>) -> PyResult<Vec<PyChange>> {
                let mut found = Vec::new();
                for text in digests.try_iter()? {
                    let text = text?;
                    let change = text
                        .extract::<&str>()?
                        .parse::<Digest>()
                        .ok()
                        .and_then(|digest| self.log.get(&digest));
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

    fn rebase(&mut self, clock: u64, state: Py<PyAny>) -> PyResult<()> {
        done(self.log.rebase(clock, &state))
    }

    /// The state before every change held. Shared: don't change it.
    #[getter]
    fn initial(&self, py: Python<'_>) -> Py<PyAny> {
        self.log.initial().clone_ref(py)
    }

    /// The current state. Shared: don't change it (copy it to keep it).
    fn current(&mut self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        done(self.log.value()).map(|state| state.clone_ref(py))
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
    fn required(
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
