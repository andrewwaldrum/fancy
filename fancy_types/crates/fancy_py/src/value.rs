//! fancy_types._core.ValueLog: a log whose state is the core's persistent
//! Value, with `Value`'s edits applied natively. Python sees the state as
//! plain lists, dicts and sets, converted when read.

use std::sync::Arc;

use fancy_core::change::{Change, ClockOrder};
use fancy_core::log::{Log, Rules};
use fancy_core::recipe::{Hash, MAX_DEPTH};
use fancy_core::value::{self, EditError, Problem, Value};
use imbl::{OrdMap, OrdSet, Vector};
use pyo3::exceptions::{PyIndexError, PyKeyError, PyOverflowError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyFrozenSet, PyInt, PyList, PySet, PyString, PyTuple};
use pyo3::{PyTraverseError, PyVisit};

use crate::change::PyChange;
use crate::log::{
    Key, PyCodec, changes_from, changes_of, done, log_methods, raise_key_error, set_of,
};
use fancy_core::required::find_required_values;
use fancy_core::rest::StateCodec;

// region: Python values to and from Values

pub(crate) fn edit_error(error: EditError) -> PyErr {
    match error.problem {
        Problem::Type => PyTypeError::new_err(error.message),
        Problem::Index => PyIndexError::new_err(error.message),
        Problem::Value => PyValueError::new_err(error.message),
        Problem::Overflow => PyOverflowError::new_err(error.message),
    }
}

fn type_name_of(object: &Bound<'_, PyAny>) -> String {
    object
        .get_type()
        .name()
        .map(|name| name.to_string())
        .unwrap_or_else(|_| "?".to_string())
}

fn scalar_of(object: &Bound<'_, PyAny>) -> PyResult<Option<Value>> {
    if object.is_none() {
        return Ok(Some(Value::Null));
    }
    if let Ok(flag) = object.cast::<PyBool>() {
        return Ok(Some(Value::Bool(flag.is_true())));
    }
    if object.is_instance_of::<PyInt>() {
        if let Ok(small) = object.extract::<i64>() {
            return Ok(Some(Value::Int(small)));
        }
        if let Ok(large) = object.extract::<u64>() {
            return Ok(Some(Value::UInt(large)));
        }
        return Err(PyValueError::new_err(format!(
            "integer out of range (i64 or u64): {object}"
        )));
    }
    if let Ok(float) = object.cast::<PyFloat>() {
        let x = float.value();
        if !x.is_finite() {
            return Err(PyValueError::new_err(format!(
                "no canonical form for {object}"
            )));
        }
        return Ok(Some(Value::Float(x)));
    }
    if let Ok(text) = object.cast::<PyString>() {
        return Ok(Some(Value::Str(Arc::from(text.to_str()?))));
    }
    Ok(None)
}

/// The Value of a Python value: None, bool, int (in i64 or u64), finite
/// float, str, list or tuple, dict with str keys, or a set of scalars.
pub(crate) fn value_of_py(object: &Bound<'_, PyAny>, depth: usize) -> PyResult<Value> {
    if let Some(scalar) = scalar_of(object)? {
        return Ok(scalar);
    }
    let inner = depth + 1;
    let too_deep =
        || PyValueError::new_err(format!("nested deeper than {MAX_DEPTH} lists and dicts"));
    if let Ok(list) = object.cast::<PyList>() {
        if inner > MAX_DEPTH {
            return Err(too_deep());
        }
        return list
            .iter()
            .map(|item| value_of_py(&item, inner))
            .collect::<PyResult<Vector<_>>>()
            .map(Value::List);
    }
    if let Ok(tuple) = object.cast::<PyTuple>() {
        if inner > MAX_DEPTH {
            return Err(too_deep());
        }
        return tuple
            .iter()
            .map(|item| value_of_py(&item, inner))
            .collect::<PyResult<Vector<_>>>()
            .map(Value::List);
    }
    if let Ok(dict) = object.cast::<PyDict>() {
        if inner > MAX_DEPTH {
            return Err(too_deep());
        }
        let mut map = OrdMap::new();
        for (key, item) in dict.iter() {
            let key = key.cast::<PyString>().map_err(|_| {
                PyTypeError::new_err(format!(
                    "this codec requires string dict keys, not {}",
                    type_name_of(&key)
                ))
            })?;
            map.insert(Arc::from(key.to_str()?), value_of_py(&item, inner)?);
        }
        return Ok(Value::Map(map));
    }
    let members = if let Ok(set) = object.cast::<PySet>() {
        Some(set.iter().collect::<Vec<_>>())
    } else {
        object
            .cast::<PyFrozenSet>()
            .ok()
            .map(|set| set.iter().collect::<Vec<_>>())
    };
    if let Some(members) = members {
        let mut set = OrdSet::new();
        for member in members {
            let scalar = scalar_of(&member)?.ok_or_else(|| {
                PyTypeError::new_err(format!(
                    "this codec requires scalar set members, not {}",
                    type_name_of(&member)
                ))
            })?;
            set.insert(scalar);
        }
        return Ok(Value::Set(set));
    }
    Err(PyTypeError::new_err(format!(
        "not a JSON value: {}",
        type_name_of(object)
    )))
}

/// A new Python value for a Value: lists, dicts and sets of its own.
pub(crate) fn py_of_value<'py>(py: Python<'py>, value: &Value) -> PyResult<Bound<'py, PyAny>> {
    Ok(match value {
        Value::Null => py.None().into_bound(py),
        Value::Bool(flag) => PyBool::new(py, *flag).to_owned().into_any(),
        Value::Int(n) => n.into_pyobject(py)?.into_any(),
        Value::UInt(n) => n.into_pyobject(py)?.into_any(),
        Value::Float(x) => PyFloat::new(py, *x).into_any(),
        Value::Str(text) => PyString::new(py, text).into_any(),
        Value::List(items) => {
            let list = PyList::empty(py);
            for item in items {
                list.append(py_of_value(py, item)?)?;
            }
            list.into_any()
        }
        Value::Map(entries) => {
            let dict = PyDict::new(py);
            for (key, item) in entries {
                dict.set_item(PyString::new(py, key), py_of_value(py, item)?)?;
            }
            dict.into_any()
        }
        Value::Set(members) => {
            let set = PySet::empty(py)?;
            for member in members {
                set.add(py_of_value(py, member)?)?;
            }
            set.into_any()
        }
    })
}

// endregion

// region: the edit rules

/// The state after one of `Value`'s edits (`["set_in", path, value]`, …):
/// the core's rules, the only copy. `state` isn't changed.
#[pyfunction]
pub(crate) fn apply_edit<'py>(
    py: Python<'py>,
    state: &Bound<'py, PyAny>,
    edit: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let payload = fancy_core::recipe::canonical_json(&crate::json_of(edit, 0)?);
    let edit = value::edit_of_payload(&payload).map_err(edit_error)?;
    let after = value::apply_edit(value_of_py(state, 0)?, &edit).map_err(edit_error)?;
    py_of_value(py, &after)
}

// endregion

// region: rules

/// `Value`'s rules: native edits, with an optional Python sort key.
pub struct PyValueRules {
    key: Option<Py<PyAny>>,
}

impl Rules for PyValueRules {
    type State = Value;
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

    fn hash_undone_by(&self, _change: &Change) -> PyResult<Option<Hash>> {
        Ok(None)
    }

    fn step_state(&self, state: Value, change: &Change) -> PyResult<Value> {
        value::step_value(state, change).map_err(edit_error)
    }

    fn snapshot_state(&self, state: &Value) -> PyResult<Value> {
        Ok(state.clone())
    }
}

/// A Value's start state kept at rest: natively when it's JSON already (no
/// codec), else through the codec's Python.
impl StateCodec<PyValueRules> for PyCodec {
    fn to_json(&self, state: &Value) -> PyResult<serde_json::Value> {
        match &self.0 {
            None => {
                let canonical = value::canonical_of(state).map_err(edit_error)?;
                serde_json::from_slice(&canonical).map_err(|e| PyValueError::new_err(e.to_string()))
            }
            Some(codec) => Python::attach(|py| {
                let json = codec.call_method1(py, "to_json", (py_of_value(py, state)?,))?;
                crate::json_of(json.bind(py), 0)
            }),
        }
    }

    fn of_json(&self, json: &serde_json::Value) -> PyResult<Value> {
        match &self.0 {
            None => Ok(value::value_of_serde(json)),
            Some(codec) => Python::attach(|py| {
                let json = crate::domains::py_of_json(py, json)?;
                value_of_py(codec.call_method1(py, "of_json", (json,))?.bind(py), 0)
            }),
        }
    }
}

// endregion

// region: reading parts natively

/// A list position from a Python index (negative counts from the end).
fn position_of(index: &Bound<'_, PyAny>, len: usize) -> PyResult<Option<usize>> {
    let n: i128 = index.extract()?;
    let at = if n < 0 { n + len as i128 } else { n };
    Ok((0..len as i128).contains(&at).then_some(at as usize))
}

/// `state[key]`, as Python indexes the state's Python value.
fn item_of<'a>(state: &'a Value, key: &Bound<'_, PyAny>) -> PyResult<ItemOf<'a>> {
    match state {
        Value::Map(entries) => {
            let found = key
                .cast::<PyString>()
                .ok()
                .and_then(|text| text.to_str().ok().and_then(|text| entries.get(text)));
            match found {
                Some(item) => Ok(ItemOf::Value(item)),
                None => Err(PyKeyError::new_err(key.clone().unbind())),
            }
        }
        Value::List(items) if key.is_instance_of::<PyInt>() => {
            match position_of(key, items.len())? {
                Some(at) => Ok(ItemOf::Value(&items[at])),
                None => Err(PyIndexError::new_err("list index out of range")),
            }
        }
        Value::Str(text) if key.is_instance_of::<PyInt>() => {
            let count = text.chars().count();
            match position_of(key, count)? {
                Some(at) => Ok(ItemOf::Char(text.chars().nth(at).expect("in range"))),
                None => Err(PyIndexError::new_err("string index out of range")),
            }
        }
        Value::List(_) | Value::Str(_) => Err(PyTypeError::new_err(format!(
            "{} indices must be integers or slices, not {}",
            state.type_name(),
            type_name_of(key)
        ))),
        _ => Err(PyTypeError::new_err(format!(
            "'{}' object is not subscriptable",
            state.type_name()
        ))),
    }
}

enum ItemOf<'a> {
    Value(&'a Value),
    Char(char),
}

fn truth_of(state: &Value) -> bool {
    match state {
        Value::Null => false,
        Value::Bool(flag) => *flag,
        Value::Int(n) => *n != 0,
        Value::UInt(n) => *n != 0,
        Value::Float(x) => *x != 0.0,
        Value::Str(text) => !text.is_empty(),
        other => other.size() != Some(0),
    }
}

// endregion

/// A replica's log of `Value` edits over a persistent value.
///
/// Args:
///     initial: The state before any change: a JSON value, or a set of
///         scalars. It is converted, so later changes to it don't count.
///     key: `key(change) -> sort key`; None sorts by (clock, replica).
#[pyclass(name = "ValueLog", module = "fancy_types._core")]
pub struct PyValueLog {
    pub(crate) log: Log<PyValueRules>,
    /// The current state as Python sees it, until the next write.
    cache: Option<Py<PyAny>>,
    /// Where each change taken is put as well, if anywhere.
    pub(crate) through: Option<fancy_core::store::SharedStore>,
}

impl PyValueLog {
    fn changed(&mut self) {
        self.cache = None;
    }

    fn state(&mut self) -> PyResult<&Value> {
        done(self.log.state())
    }
}

log_methods!(PyValueLog, {
    #[new]
    #[pyo3(signature = (initial, key = None))]
    fn new(initial: &Bound<'_, PyAny>, key: Option<Py<PyAny>>) -> PyResult<Self> {
        Ok(PyValueLog {
            log: Log::new(PyValueRules { key }, value_of_py(initial, 0)?),
            cache: None,
            through: None,
        })
    }

    /// Writes one of `Value`'s edits as a change, if it applies to the
    /// current state (see `value::edit_to_write`, `Log::write_checked`):
    /// its payload is its canonical JSON, a negative list index is
    /// written as the position it means now, and an edit that fails is
    /// never written.
    ///
    /// Raises:
    ///     ValueError: If the edit is unknown, or doesn't fit the state.
    ///     TypeError: If the state isn't the kind the edit needs, or the
    ///         edit holds what JSON can't.
    ///     IndexError, KeyError: For a list index or dict key that isn't
    ///         there.
    fn write_edit(&mut self, replica: &str, edit: &Bound<'_, PyAny>) -> PyResult<PyChange> {
        let edit = value::edit_to_write(self.state()?, crate::json_of(edit, 0)?);
        let payload = fancy_core::recipe::canonical_json(&edit);
        let written = done(self.log.write_change_checked(replica, &payload));
        self.changed();
        let written = written?;
        crate::log::put_through(&self.through, &self.log, std::slice::from_ref(&written))?;
        Ok(PyChange::of(written))
    }

    fn rebase_onto(&mut self, clock: u64, state: &Bound<'_, PyAny>) -> PyResult<()> {
        let state = value_of_py(state, 0)?;
        let rebased = done(self.log.rebase_onto(clock, &state));
        self.changed();
        rebased
    }

    /// The state before every change held, a new copy.
    #[getter]
    fn initial<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        py_of_value(py, self.log.initial())
    }

    /// The current state, converted once per write. Shared: don't change
    /// it (copy it to keep it).
    fn current_state(&mut self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        if let Some(cached) = &self.cache {
            return Ok(cached.clone_ref(py));
        }
        let converted = py_of_value(py, self.state()?)?.unbind();
        self.cache = Some(converted.clone_ref(py));
        Ok(converted)
    }

    /// The current state, a new copy.
    fn copy_state<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        py_of_value(py, self.state()?)
    }

    /// The state made by the changes up to a clock (all if None), a copy.
    #[pyo3(signature = (through = None))]
    fn state_through<'py>(
        &mut self,
        py: Python<'py>,
        through: Option<u64>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let state = done(self.log.state_through(through))?;
        py_of_value(py, &state)
    }

    /// The offered changes needed to reach the state this log's initial
    /// state, `held` and all of `offered` replay to; `held` is every
    /// change held if None. Natively, replaying only related edits.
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
        let kept = find_required_values(self.log.rules(), self.log.initial(), &held, &offered);
        let key_error = raise_key_error();
        let kept = kept?;
        key_error?;
        Ok(changes_of(kept))
    }

    // region: reading parts natively

    /// The current state's Python type name.
    fn state_type_name(&mut self) -> PyResult<&'static str> {
        Ok(self.state()?.type_name())
    }

    /// `len(state)`.
    fn state_length(&mut self) -> PyResult<usize> {
        let state = self.state()?;
        match state {
            Value::Str(text) => Ok(text.chars().count()),
            other => other.size().ok_or_else(|| {
                PyTypeError::new_err(format!(
                    "object of type '{}' has no len()",
                    other.type_name()
                ))
            }),
        }
    }

    /// `bool(state)`.
    fn is_state_truthy(&mut self) -> PyResult<bool> {
        Ok(truth_of(self.state()?))
    }

    /// `state[key]`, a new copy, for a str or int key.
    fn state_item<'py>(
        &mut self,
        py: Python<'py>,
        key: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        match item_of(self.state()?, key)? {
            ItemOf::Value(item) => py_of_value(py, item),
            ItemOf::Char(letter) => {
                Ok(PyString::new(py, letter.encode_utf8(&mut [0; 4])).into_any())
            }
        }
    }

    /// `key in state` for a dict and a str key; None where Python must
    /// decide (its equality isn't the core's: `1 == 1.0`).
    fn has_state_key(&mut self, key: &Bound<'_, PyAny>) -> PyResult<Option<bool>> {
        let (Value::Map(entries), Ok(text)) = (self.state()?, key.cast::<PyString>()) else {
            return Ok(None);
        };
        Ok(Some(entries.contains_key(text.to_str()?)))
    }

    /// Whether two logs hold the same current state, compared natively:
    /// shared parts are skipped, and `1`, `1.0` and `True` differ.
    fn has_same_state(&mut self, mut other: PyRefMut<'_, PyValueLog>) -> PyResult<bool> {
        let mine = self.state()?.clone();
        Ok(&mine == other.state()?)
    }

    // endregion

    // region: garbage collection

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.log.rules().key)?;
        visit.call(&self.cache)?;
        Ok(())
    }

    fn __clear__(&mut self) {
        self.log = Log::new(PyValueRules { key: None }, Value::Null);
        self.cache = None;
    }

    // endregion
});
