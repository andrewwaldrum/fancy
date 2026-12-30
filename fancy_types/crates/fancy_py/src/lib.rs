//! fancy_types._core: the Python binding over fancy_core.
//!
//! Python values cross as JSON values: None, bool, int (in i64 or u64),
//! float (finite), str, list and tuple, dict with str keys.

mod change;
mod dependent;
mod domains;
mod horizon;
mod log;
mod store;
mod value;

use fancy_core::recipe::{self, Hash, Kind, MAX_DEPTH};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};
use serde_json::{Map, Number, Value};

// region: Python values to JSON values

pub(crate) fn json_of(object: &Bound<'_, PyAny>, depth: usize) -> PyResult<Value> {
    if object.is_none() {
        return Ok(Value::Null);
    }
    if let Ok(flag) = object.cast::<PyBool>() {
        return Ok(Value::Bool(flag.is_true()));
    }
    if object.is_instance_of::<PyInt>() {
        if let Ok(small) = object.extract::<i64>() {
            return Ok(small.into());
        }
        if let Ok(large) = object.extract::<u64>() {
            return Ok(large.into());
        }
        return Err(PyValueError::new_err(format!(
            "integer out of range (i64 or u64): {object}"
        )));
    }
    if let Ok(float) = object.cast::<PyFloat>() {
        let number = Number::from_f64(float.value())
            .ok_or_else(|| PyValueError::new_err(format!("no canonical form for {object}")))?;
        return Ok(Value::Number(number));
    }
    if let Ok(text) = object.cast::<PyString>() {
        return Ok(Value::String(text.to_str()?.to_owned()));
    }
    let inner = depth + 1;
    let is_container = object.is_instance_of::<PyList>()
        || object.is_instance_of::<PyTuple>()
        || object.is_instance_of::<PyDict>();
    if is_container && inner > MAX_DEPTH {
        return Err(PyValueError::new_err(format!(
            "nested deeper than {MAX_DEPTH} lists and dicts"
        )));
    }
    if let Ok(list) = object.cast::<PyList>() {
        return list
            .iter()
            .map(|item| json_of(&item, inner))
            .collect::<PyResult<_>>()
            .map(Value::Array);
    }
    if let Ok(tuple) = object.cast::<PyTuple>() {
        return tuple
            .iter()
            .map(|item| json_of(&item, inner))
            .collect::<PyResult<_>>()
            .map(Value::Array);
    }
    if let Ok(dict) = object.cast::<PyDict>() {
        let mut map = Map::new();
        for (key, item) in dict.iter() {
            let key = key.cast::<PyString>().map_err(|_| {
                PyTypeError::new_err(format!("dict keys must be str, not {}", type_name_of(&key)))
            })?;
            map.insert(key.to_str()?.to_owned(), json_of(&item, inner)?);
        }
        return Ok(Value::Object(map));
    }
    Err(PyTypeError::new_err(format!(
        "not a JSON value: {}",
        type_name_of(object)
    )))
}

fn type_name_of(object: &Bound<'_, PyAny>) -> String {
    object
        .get_type()
        .name()
        .map(|name| name.to_string())
        .unwrap_or_else(|_| "?".to_string())
}

pub(crate) fn kind_of(name: &str) -> PyResult<Kind<'_>> {
    Kind::new(name).map_err(|error| PyValueError::new_err(error.to_string()))
}

pub(crate) fn hash_of_text(text: &str) -> PyResult<Hash> {
    text.parse::<Hash>()
        .map_err(|error| PyValueError::new_err(error.to_string()))
}

// endregion

// region: functions

/// The canonical JSON of a value, as bytes.
#[pyfunction]
fn canonical_json<'py>(
    py: Python<'py>,
    value: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyBytes>> {
    let value = json_of(value, 0)?;
    Ok(PyBytes::new(py, &recipe::canonical_json(&value)))
}

/// The canonical JSON of JSON text, read the way the reference reads it.
#[pyfunction]
fn canonical_of_text<'py>(py: Python<'py>, text: &str) -> PyResult<Bound<'py, PyBytes>> {
    let value = recipe::serde_value_of_json(text)
        .map_err(|error| PyValueError::new_err(error.to_string()))?;
    Ok(PyBytes::new(py, &recipe::canonical_json(&value)))
}

/// The hash of a value of some kind (recipe fj1).
#[pyfunction]
fn hash_value(kind: &str, value: &Bound<'_, PyAny>) -> PyResult<String> {
    let kind = kind_of(kind)?;
    Ok(recipe::hash_value(kind, &json_of(value, 0)?).to_string())
}

/// The hash of bytes of some kind (recipe fb1).
#[pyfunction]
fn hash_bytes(kind: &str, data: &[u8]) -> PyResult<String> {
    Ok(recipe::hash_bytes(kind_of(kind)?, data).to_string())
}

/// The hash that names a change.
#[pyfunction]
fn hash_change(clock: u64, replica: &str, covers: Vec<String>, payload: &[u8]) -> PyResult<String> {
    let covers = covers
        .iter()
        .map(|text| hash_of_text(text))
        .collect::<PyResult<Vec<_>>>()?;
    Ok(recipe::hash_change(clock, replica, &covers, payload).to_string())
}

/// The name of the recipe a hash was taken under.
#[pyfunction]
fn recipe_of(hash: &str) -> PyResult<&'static str> {
    Ok(hash_of_text(hash)?.recipe.name())
}

// endregion

#[pymodule]
fn _core(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("MAX_DEPTH", MAX_DEPTH)?;
    module.add_class::<change::PyChange>()?;
    module.add_class::<log::PyLog>()?;
    module.add_class::<value::PyValueLog>()?;
    module.add_class::<store::PyStore>()?;
    module.add_class::<store::PyRefs>()?;
    module.add_class::<store::PyMeta>()?;
    module.add_function(wrap_pyfunction!(store::memory_store, module)?)?;
    module.add_function(wrap_pyfunction!(store::dir_store, module)?)?;
    module.add_function(wrap_pyfunction!(store::pack_store, module)?)?;
    module.add_function(wrap_pyfunction!(store::cached_store, module)?)?;
    module.add_function(wrap_pyfunction!(store::layered_store, module)?)?;
    module.add_function(wrap_pyfunction!(store::placed_store, module)?)?;
    module.add_function(wrap_pyfunction!(store::kept_store, module)?)?;
    module.add_function(wrap_pyfunction!(store::memory_refs, module)?)?;
    module.add_function(wrap_pyfunction!(store::read_head, module)?)?;
    module.add_function(wrap_pyfunction!(store::head_history, module)?)?;
    module.add_function(wrap_pyfunction!(store::changes_of_head, module)?)?;
    module.add_function(wrap_pyfunction!(store::dir_refs, module)?)?;
    module.add_function(wrap_pyfunction!(canonical_json, module)?)?;
    module.add_function(wrap_pyfunction!(canonical_of_text, module)?)?;
    module.add_function(wrap_pyfunction!(hash_value, module)?)?;
    module.add_function(wrap_pyfunction!(hash_bytes, module)?)?;
    module.add_function(wrap_pyfunction!(hash_change, module)?)?;
    module.add_function(wrap_pyfunction!(recipe_of, module)?)?;
    module.add_function(wrap_pyfunction!(log::required_changes, module)?)?;
    module.add_function(wrap_pyfunction!(value::apply_edit, module)?)?;
    module.add_function(wrap_pyfunction!(dependent::hash_of_node, module)?)?;
    module.add_function(wrap_pyfunction!(dependent::find_components, module)?)?;
    module.add_function(wrap_pyfunction!(dependent::component_hash, module)?)?;
    module.add_function(wrap_pyfunction!(dependent::plan_updates, module)?)?;
    module.add_function(wrap_pyfunction!(domains::check_domain_path, module)?)?;
    module.add_function(wrap_pyfunction!(domains::check_domain, module)?)?;
    module.add_function(wrap_pyfunction!(domains::domain_line, module)?)?;
    module.add_function(wrap_pyfunction!(domains::parse_domains, module)?)?;
    module.add_function(wrap_pyfunction!(domains::dump_domains, module)?)?;
    module.add_function(wrap_pyfunction!(domains::configure, module)?)?;
    module.add_function(wrap_pyfunction!(domains::configuration_id, module)?)?;
    module.add_function(wrap_pyfunction!(domains::parse_declared_value, module)?)?;
    module.add_function(wrap_pyfunction!(horizon::horizon_of, module)?)?;
    module.add_function(wrap_pyfunction!(horizon::snap_clock, module)?)?;
    module.add_function(wrap_pyfunction!(horizon::agreed_clock, module)?)?;
    module.add_function(wrap_pyfunction!(horizon::diverged_clocks, module)?)?;
    Ok(())
}
