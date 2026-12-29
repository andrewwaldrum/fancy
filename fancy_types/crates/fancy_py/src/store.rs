//! fancy_types._core's Store, Refs and Meta: the core's stores, and any
//! Python object with the same four methods, composed alike.

use std::cell::RefCell;
use std::sync::Arc;

use fancy_core::pack::PackStore;
use fancy_core::recipe::{self, Digest, Recipe};
use fancy_core::store::{
    self, Cached, DirRefs, DirStore, Kept, Layered, MemoryRefs, MemoryStore, Meta, Object, Placed,
    RefName, SharedRefs, SharedStore, Store, StoreError,
};
use pyo3::exceptions::{PyFileExistsError, PyOSError, PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PySet};

use crate::change::PyChange;
use crate::domains::py_of_json;
use crate::{digest_of_text, json_of, kind_of};

// region: errors

thread_local! {
    /// The exception a Python store or function raised, kept while the core
    /// unwinds, so the caller gets it as it was raised.
    static RAISED: RefCell<Option<PyErr>> = const { RefCell::new(None) };
}

fn kept_raised(error: PyErr) -> StoreError {
    let why = error.to_string();
    RAISED.with(|slot| *slot.borrow_mut() = Some(error));
    StoreError::User(why)
}

pub(crate) fn py_store_error(error: StoreError) -> PyErr {
    if let StoreError::User(why) = &error {
        return RAISED
            .with(|slot| slot.borrow_mut().take())
            .unwrap_or_else(|| PyRuntimeError::new_err(why.clone()));
    }
    let text = error.to_string();
    match error {
        StoreError::Io { .. } => PyOSError::new_err(text),
        StoreError::Locked(_) => PyFileExistsError::new_err(text),
        StoreError::Missing(_) => pyo3::exceptions::PyKeyError::new_err(text),
        _ => PyValueError::new_err(text),
    }
}

pub(crate) fn done<T>(result: Result<T, StoreError>) -> PyResult<T> {
    result.map_err(py_store_error)
}

// endregion

// region: a store written in Python

/// A Python object as a store: `put(digest, kind, body)`, `get(digest)`
/// giving `(kind, body)` or None, `has(digest)`, and `digests()`. What it
/// gives back is checked against the digest asked for.
struct PythonStore(Py<PyAny>);

impl PythonStore {
    fn call<T>(
        &self,
        name: &str,
        args: impl for<'py> FnOnce(Python<'py>) -> PyResult<Bound<'py, pyo3::types::PyTuple>>,
        read: impl for<'py> FnOnce(&Bound<'py, PyAny>) -> PyResult<T>,
    ) -> Result<T, StoreError> {
        Python::attach(|py| {
            let args = args(py)?;
            let out = self.0.bind(py).call_method1(name, args)?;
            read(&out)
        })
        .map_err(kept_raised)
    }
}

impl Store for PythonStore {
    fn put(&self, digest: Digest, object: &Object) -> Result<(), StoreError> {
        self.call(
            "put",
            |py| {
                pyo3::types::PyTuple::new(
                    py,
                    [
                        digest.to_string().into_pyobject(py)?.into_any(),
                        object.kind.as_str().into_pyobject(py)?.into_any(),
                        PyBytes::new(py, &object.body).into_any(),
                    ],
                )
            },
            |_| Ok(()),
        )
    }

    fn get(&self, digest: &Digest) -> Result<Option<Object>, StoreError> {
        let got = self.call(
            "get",
            |py| pyo3::types::PyTuple::new(py, [digest.to_string()]),
            |out| {
                if out.is_none() {
                    return Ok(None);
                }
                let (kind, body): (String, Vec<u8>) = out.extract()?;
                kind_of(&kind)?;
                Ok(Some(Object {
                    kind,
                    body: body.into(),
                }))
            },
        )?;
        got.map(|object| store::checked(digest, object)).transpose()
    }

    fn has(&self, digest: &Digest) -> Result<bool, StoreError> {
        self.call(
            "has",
            |py| pyo3::types::PyTuple::new(py, [digest.to_string()]),
            |out| out.is_truthy(),
        )
    }

    fn digests(&self) -> Result<Vec<Digest>, StoreError> {
        self.call(
            "digests",
            |py| Ok(pyo3::types::PyTuple::empty(py)),
            |out| {
                out.try_iter()?
                    .map(|item| digest_of_text(item?.extract::<&str>()?))
                    .collect()
            },
        )
    }
}

/// The core's store inside a Store, or a Python object as one.
pub(crate) fn store_of(object: &Bound<'_, PyAny>) -> PyResult<SharedStore> {
    if let Ok(native) = object.cast::<PyStore>() {
        return Ok(native.get().inner.clone());
    }
    for method in ["put", "get", "has", "digests"] {
        if !object.hasattr(method)? {
            return Err(pyo3::exceptions::PyTypeError::new_err(format!(
                "a store has put, get, has and digests: {} has no {method}",
                object.get_type().name()?
            )));
        }
    }
    Ok(Arc::new(PythonStore(object.clone().unbind())))
}

// endregion

// region: Store

/// Content by digest, never changed: the same digest always names the same
/// object. Made by `memory_store`, `dir_store`, `cached`, `layered`,
/// `placed` and `kept`.
#[pyclass(frozen, name = "Store", module = "fancy_types")]
pub struct PyStore {
    inner: SharedStore,
    about: String,
}

fn made(inner: impl Store + 'static, about: String) -> PyStore {
    PyStore {
        inner: Arc::new(inner),
        about,
    }
}

#[pymethods]
impl PyStore {
    /// Puts bytes of a kind (recipe fb1), and returns their digest.
    #[pyo3(signature = (body, kind = "blob"))]
    fn put(&self, py: Python<'_>, body: &[u8], kind: &str) -> PyResult<String> {
        let kind = kind_of(kind)?;
        let store = &self.inner;
        done(py.detach(|| store::put_object(store.as_ref(), Recipe::Fb1, kind, body)))
            .map(|d| d.to_string())
    }

    /// Puts a JSON value of a kind as its canonical JSON (recipe fj1), and
    /// returns its digest: the value's `hash_value`.
    #[pyo3(signature = (value, kind = "value"))]
    fn put_value(&self, py: Python<'_>, value: &Bound<'_, PyAny>, kind: &str) -> PyResult<String> {
        let kind = kind_of(kind)?;
        let body = recipe::canonical_json(&json_of(value, 0)?);
        let store = &self.inner;
        done(py.detach(|| store::put_object(store.as_ref(), Recipe::Fj1, kind, &body)))
            .map(|d| d.to_string())
    }

    /// Puts a change under its own digest, and returns that.
    fn put_change(&self, py: Python<'_>, change: &PyChange) -> PyResult<String> {
        let store = &self.inner;
        done(py.detach(|| store::put_change(store.as_ref(), &change.inner))).map(|d| d.to_string())
    }

    /// Puts each of some changes. Returns how many.
    fn put_changes(&self, py: Python<'_>, changes: &Bound<'_, PyAny>) -> PyResult<usize> {
        let changes = crate::log::changes_from(changes)?;
        let store = &self.inner;
        done(py.detach(|| {
            for change in &changes {
                store::put_change(store.as_ref(), change)?;
            }
            Ok(changes.len())
        }))
    }

    /// `(kind, body)` held under a digest, or None.
    fn get<'py>(
        &self,
        py: Python<'py>,
        digest: &str,
    ) -> PyResult<Option<(String, Bound<'py, PyBytes>)>> {
        let digest = digest_of_text(digest)?;
        let store = &self.inner;
        let found = done(py.detach(|| store.get(&digest)))?;
        Ok(found.map(|object| (object.kind, PyBytes::new(py, &object.body))))
    }

    /// The JSON value held under an fj1 digest, or None.
    fn get_value<'py>(&self, py: Python<'py>, digest: &str) -> PyResult<Option<Bound<'py, PyAny>>> {
        let digest = digest_of_text(digest)?;
        if digest.recipe != Recipe::Fj1 {
            return Err(PyValueError::new_err(format!(
                "not an fj1 digest: {digest}"
            )));
        }
        let store = &self.inner;
        let Some(object) = done(py.detach(|| store.get(&digest)))? else {
            return Ok(None);
        };
        let text =
            std::str::from_utf8(&object.body).map_err(|e| PyValueError::new_err(e.to_string()))?;
        let value =
            recipe::value_of_json(text).map_err(|e| PyValueError::new_err(e.to_string()))?;
        py_of_json(py, &value).map(Some)
    }

    /// The change held under a digest, or None. ValueError if what's held
    /// there isn't a change.
    fn get_change(&self, py: Python<'_>, digest: &str) -> PyResult<Option<PyChange>> {
        let digest = digest_of_text(digest)?;
        let store = &self.inner;
        done(py.detach(|| store::get_change(store.as_ref(), &digest))).map(|c| c.map(PyChange::of))
    }

    /// The changes held under some digests, in their order; those not held
    /// are left out.
    fn get_changes(&self, py: Python<'_>, digests: Vec<String>) -> PyResult<Vec<PyChange>> {
        let digests = digests
            .iter()
            .map(|d| digest_of_text(d))
            .collect::<PyResult<Vec<_>>>()?;
        let store = &self.inner;
        let found = done(py.detach(|| {
            digests
                .iter()
                .filter_map(|d| store::get_change(store.as_ref(), d).transpose())
                .collect::<Result<Vec<_>, _>>()
        }))?;
        Ok(found.into_iter().map(PyChange::of).collect())
    }

    fn has(&self, py: Python<'_>, digest: &str) -> PyResult<bool> {
        let digest = digest_of_text(digest)?;
        let store = &self.inner;
        done(py.detach(|| store.has(&digest)))
    }

    fn __contains__(&self, py: Python<'_>, digest: &str) -> PyResult<bool> {
        self.has(py, digest)
    }

    /// Every digest held.
    fn digests<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PySet>> {
        let store = &self.inner;
        let digests = done(py.detach(|| store.digests()))?;
        PySet::new(py, digests.iter().map(|d| d.to_string()))
    }

    /// Drops every object `keep(meta)` is false of, and returns how many
    /// went: the one way anything leaves a store. `keep` mustn't use the
    /// store. RuntimeError from a store that can't drop anything.
    fn retain(&self, py: Python<'_>, keep: Py<PyAny>) -> PyResult<usize> {
        let keep = move |meta: &Meta| {
            Python::attach(|py| keep.bind(py).call1((PyMeta::of(meta),))?.is_truthy())
                .map_err(kept_raised)
        };
        let store = &self.inner;
        done(py.detach(|| store.retain(&keep)))
    }

    fn __repr__(&self) -> String {
        self.about.clone()
    }
}

/// A store in memory.
#[pyfunction]
pub(crate) fn memory_store() -> PyStore {
    made(MemoryStore::new(), "memory_store()".into())
}

/// A store in a directory, laid out like git's objects:
/// `<root>/objects/<recipe>/<2 hex>/<62 hex>`. Made when first put to.
#[pyfunction]
pub(crate) fn dir_store(root: std::path::PathBuf) -> PyStore {
    let about = format!("dir_store({:?})", root.display().to_string());
    made(DirStore::new(root), about)
}

/// A store in a directory, many objects to a file: records appended to
/// `<root>/packs/<n>.pack`, indexed in memory. Processes can share one.
/// Made when first put to.
#[pyfunction]
pub(crate) fn pack_store(root: std::path::PathBuf) -> PyStore {
    let about = format!("pack_store({:?})", root.display().to_string());
    made(PackStore::new(root), about)
}

/// A store read through a cache in memory of at most `budget` bytes: the
/// objects used most recently.
#[pyfunction]
pub(crate) fn cached(store: &Bound<'_, PyAny>, budget: usize) -> PyResult<PyStore> {
    let about = format!("cached({}, {budget})", store.repr()?);
    Ok(made(Cached::new(store_of(store)?, budget), about))
}

/// Reads through `fast` to `slow`, filling `fast`; writes to both.
#[pyfunction]
pub(crate) fn layered(fast: &Bound<'_, PyAny>, slow: &Bound<'_, PyAny>) -> PyResult<PyStore> {
    let about = format!("layered({}, {})", fast.repr()?, slow.repr()?);
    Ok(made(Layered::new(store_of(fast)?, store_of(slow)?), about))
}

/// Puts each object in `stores[choose(meta)]`, and reads from whichever
/// holds it.
#[pyfunction]
pub(crate) fn placed(choose: Py<PyAny>, stores: &Bound<'_, PyAny>) -> PyResult<PyStore> {
    let mut inner = Vec::new();
    let mut abouts = Vec::new();
    for store in stores.try_iter()? {
        let store = store?;
        abouts.push(store.repr()?.to_string());
        inner.push(store_of(&store)?);
    }
    let choose: store::Choose = Box::new(move |meta| {
        Python::attach(|py| {
            choose
                .bind(py)
                .call1((PyMeta::of(meta),))?
                .extract::<usize>()
        })
        .map_err(kept_raised)
    });
    let about = format!("placed(…, [{}])", abouts.join(", "));
    Ok(made(Placed::new(choose, inner), about))
}

/// Keeps in memory each object `keep(meta)` is true of, from when it's put
/// or first read; reads the rest from `store`.
#[pyfunction]
pub(crate) fn kept(keep: Py<PyAny>, store: &Bound<'_, PyAny>) -> PyResult<PyStore> {
    let keep: store::Keep = Box::new(move |meta| {
        Python::attach(|py| keep.bind(py).call1((PyMeta::of(meta),))?.is_truthy())
            .map_err(kept_raised)
    });
    let about = format!("kept(…, {})", store.repr()?);
    Ok(made(Kept::new(keep, store_of(store)?), about))
}

// endregion

// region: Meta

/// What a placement function sees of an object.
///
/// Attributes:
///     digest: Its digest.
///     kind: Its kind ("change", "blob", ...).
///     size: Its size in bytes, as kept.
///     clock: A change's clock; None for other kinds.
///     replica: A change's replica; None for other kinds.
#[pyclass(frozen, name = "Meta", module = "fancy_types")]
pub struct PyMeta {
    #[pyo3(get)]
    digest: String,
    #[pyo3(get)]
    kind: String,
    #[pyo3(get)]
    size: usize,
    #[pyo3(get)]
    clock: Option<u64>,
    #[pyo3(get)]
    replica: Option<String>,
}

impl PyMeta {
    fn of(meta: &Meta) -> PyMeta {
        PyMeta {
            digest: meta.digest.to_string(),
            kind: meta.kind.clone(),
            size: meta.size,
            clock: meta.clock,
            replica: meta.replica.clone(),
        }
    }
}

#[pymethods]
impl PyMeta {
    fn __repr__(&self) -> String {
        format!(
            "Meta(kind={:?}, size={}, clock={:?}, replica={:?})",
            self.kind, self.size, self.clock, self.replica
        )
    }
}

// endregion

// region: Refs

/// Names that point at digests: the only state that changes. A name is
/// parts split by '/', each of ASCII letters, digits, '.', '_' and '-'.
#[pyclass(frozen, name = "Refs", module = "fancy_types")]
pub struct PyRefs {
    inner: SharedRefs,
}

fn name_of(name: &str) -> PyResult<RefName> {
    done(RefName::new(name))
}

fn maybe_digest(text: Option<&str>) -> PyResult<Option<Digest>> {
    text.map(digest_of_text).transpose()
}

#[pymethods]
impl PyRefs {
    /// The digest a name points at, or None.
    fn read(&self, py: Python<'_>, name: &str) -> PyResult<Option<String>> {
        let name = name_of(name)?;
        let refs = &self.inner;
        done(py.detach(|| refs.read(&name))).map(|d| d.map(|d| d.to_string()))
    }

    /// Points `name` at `new` (None removes it) if it points at `expected`
    /// now (None: if it isn't there). False, and nothing changed, if not.
    /// FileExistsError if another swap holds the name's lock.
    #[pyo3(signature = (name, expected, new))]
    fn swap(
        &self,
        py: Python<'_>,
        name: &str,
        expected: Option<&str>,
        new: Option<&str>,
    ) -> PyResult<bool> {
        let name = name_of(name)?;
        let (expected, new) = (maybe_digest(expected)?, maybe_digest(new)?);
        let refs = &self.inner;
        done(py.detach(|| refs.swap(&name, expected, new)))
    }

    /// Every name, sorted.
    fn names(&self, py: Python<'_>) -> PyResult<Vec<String>> {
        let refs = &self.inner;
        done(py.detach(|| refs.names())).map(|names| names.iter().map(|n| n.to_string()).collect())
    }
}

/// Refs in memory.
#[pyfunction]
pub(crate) fn memory_refs() -> PyRefs {
    PyRefs {
        inner: Arc::new(MemoryRefs::new()),
    }
}

/// Refs in a directory, as git keeps them: `<root>/refs/<name>`.
#[pyfunction]
pub(crate) fn dir_refs(root: std::path::PathBuf) -> PyRefs {
    PyRefs {
        inner: Arc::new(DirRefs::new(root)),
    }
}

// endregion

// region: heads

/// The head under a digest, as its JSON: `base`, `changes`, `clock`,
/// `previous`, `retired`, `state`. KeyError if it isn't held, ValueError
/// if what's held isn't a head.
#[pyfunction]
pub(crate) fn read_head<'py>(
    py: Python<'py>,
    store: &Bound<'py, PyAny>,
    digest: &str,
) -> PyResult<Bound<'py, PyAny>> {
    let store = store_of(store)?;
    let digest = digest_of_text(digest)?;
    let head = done(py.detach(|| fancy_core::rest::get_head(store.as_ref(), &digest)))?;
    py_of_json(py, &head.to_json())
}

/// Every head from `digest` back through those it replaced, newest first.
#[pyfunction]
pub(crate) fn head_history(
    py: Python<'_>,
    store: &Bound<'_, PyAny>,
    digest: &str,
) -> PyResult<Vec<String>> {
    let store = store_of(store)?;
    let digest = digest_of_text(digest)?;
    let heads = done(py.detach(|| fancy_core::rest::history(store.as_ref(), &digest)))?;
    Ok(heads.iter().map(|d| d.to_string()).collect())
}

// endregion

/// Where a head starts: `(base, state, previous)`, without its changes.
#[pyfunction]
pub(crate) fn head_start(
    py: Python<'_>,
    store: &Bound<'_, PyAny>,
    digest: &str,
) -> PyResult<(Option<u64>, String, Option<String>)> {
    let store = store_of(store)?;
    let digest = digest_of_text(digest)?;
    let head = done(py.detach(|| fancy_core::rest::get_head(store.as_ref(), &digest)))?;
    Ok((
        head.base,
        head.state.to_string(),
        head.previous.map(|d| d.to_string()),
    ))
}
