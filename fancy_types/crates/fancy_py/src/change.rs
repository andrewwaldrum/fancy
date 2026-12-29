//! fancy_types.Change: the core's Change, as a Python class.

use std::hash::{DefaultHasher, Hash, Hasher};

use fancy_core::change::Change;
use pyo3::basic::CompareOp;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyTuple};

use crate::digest_of_text;

/// One edit, as written by one replica.
///
/// Attributes:
///     clock: The Lamport clock when the change was written.
///     replica: The name of the replica that wrote it.
///     payload: The encoded edit.
///     covers: The digests of the changes this one replaces (a squash),
///         sorted. Empty for an ordinary change.
#[pyclass(frozen, name = "Change", module = "fancy_types")]
#[derive(Clone)]
pub struct PyChange {
    pub inner: Change,
}

impl PyChange {
    pub fn of(inner: Change) -> Self {
        PyChange { inner }
    }
}

#[pymethods]
impl PyChange {
    #[new]
    #[pyo3(signature = (clock, replica, payload, covers = Vec::new()))]
    fn new(clock: u64, replica: &str, payload: &[u8], covers: Vec<String>) -> PyResult<Self> {
        let covers = covers
            .iter()
            .map(|text| digest_of_text(text))
            .collect::<PyResult<Vec<_>>>()?;
        Ok(PyChange::of(Change::new(clock, replica, payload, covers)))
    }

    /// The change that replaces a run of changes: at the run's latest
    /// clock, covering each of them and whatever they covered. None for an
    /// empty run.
    #[staticmethod]
    fn combining(
        replica: &str,
        payload: &[u8],
        run: &Bound<'_, PyAny>,
    ) -> PyResult<Option<PyChange>> {
        let run = crate::log::changes_from(run)?;
        Ok(Change::combining(replica, payload, &run).map(PyChange::of))
    }

    #[getter]
    fn clock(&self) -> u64 {
        self.inner.clock()
    }

    #[getter]
    fn replica(&self) -> &str {
        self.inner.replica()
    }

    #[getter]
    fn payload<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new(py, self.inner.payload())
    }

    #[getter]
    fn covers<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        PyTuple::new(
            py,
            self.inner.covers().iter().map(|digest| digest.to_string()),
        )
    }

    /// The body this change is hashed and kept by: the canonical JSON of
    /// `[clock, replica, covers]`, a newline, then the payload.
    fn body<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new(py, &self.inner.body())
    }

    /// The change a body stands for. ValueError if it isn't one.
    #[staticmethod]
    fn of_body(body: &[u8]) -> PyResult<PyChange> {
        Change::of_body(body)
            .map(PyChange::of)
            .ok_or_else(|| pyo3::exceptions::PyValueError::new_err("not a change body"))
    }

    /// The digest that names this change (recipe fb1, kind "change").
    fn digest(&self) -> String {
        self.inner.digest().to_string()
    }

    fn __richcmp__(&self, other: &Bound<'_, PyAny>, op: CompareOp, py: Python<'_>) -> Py<PyAny> {
        let Ok(other) = other.cast::<PyChange>() else {
            return py.NotImplemented();
        };
        let same = self.inner == other.get().inner;
        match op {
            CompareOp::Eq => same
                .into_pyobject(py)
                .unwrap()
                .to_owned()
                .into_any()
                .unbind(),
            CompareOp::Ne => (!same)
                .into_pyobject(py)
                .unwrap()
                .to_owned()
                .into_any()
                .unbind(),
            _ => py.NotImplemented(),
        }
    }

    fn __hash__(&self) -> u64 {
        let mut hasher = DefaultHasher::new();
        self.inner.digest().hash(&mut hasher);
        hasher.finish()
    }

    fn __repr__(slf: &Bound<'_, Self>) -> PyResult<String> {
        let me = slf.get();
        let py = slf.py();
        Ok(format!(
            "Change(clock={}, replica={}, payload={}, covers={})",
            me.inner.clock(),
            me.inner.replica().into_pyobject(py)?.repr()?,
            PyBytes::new(py, me.inner.payload()).repr()?,
            me.covers(py)?.repr()?,
        ))
    }

    fn __reduce__<'py>(
        slf: &Bound<'py, Self>,
    ) -> PyResult<(Bound<'py, PyAny>, Bound<'py, PyTuple>)> {
        let py = slf.py();
        let me = slf.get();
        let args = (
            me.inner.clock(),
            me.inner.replica(),
            me.payload(py),
            me.covers(py)?,
        );
        Ok((slf.get_type().into_any(), args.into_pyobject(py)?))
    }

    fn __copy__(slf: Py<Self>) -> Py<Self> {
        slf
    }

    fn __deepcopy__(slf: Py<Self>, _memo: &Bound<'_, PyAny>) -> Py<Self> {
        slf
    }
}
