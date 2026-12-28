//! The core's domain rules. A domain crosses as (name, kind, path,
//! source, value), an equation as (domain, kind, value, candidates), and
//! the kind rules as {kind: (path, valued)}. Errors are ValueErrors.

use std::collections::BTreeMap;

use fancy_core::domains::{self, Domain, DomainError, Equation, KindRule, KindRules};
use fancy_core::value::value_of_serde;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use serde_json::Value;

use crate::json_of;
use crate::value::py_of_value;

type DomainTuple<'py> = (
    String,
    String,
    Option<String>,
    Option<String>,
    Bound<'py, PyAny>,
);
type EquationTuple<'py> = (String, String, Bound<'py, PyAny>, Vec<Bound<'py, PyAny>>);

fn domain_error(error: DomainError) -> PyErr {
    PyValueError::new_err(error.0)
}

pub(crate) fn py_of_json<'py>(py: Python<'py>, value: &Value) -> PyResult<Bound<'py, PyAny>> {
    py_of_value(py, &value_of_serde(value))
}

fn domain_of(domain: DomainTuple<'_>) -> PyResult<Domain> {
    let (name, kind, path, source, value) = domain;
    Ok(Domain {
        name,
        kind,
        path,
        source,
        value: json_of(&value, 0)?,
    })
}

fn tuple_of<'py>(py: Python<'py>, domain: &Domain) -> PyResult<DomainTuple<'py>> {
    Ok((
        domain.name.clone(),
        domain.kind.clone(),
        domain.path.clone(),
        domain.source.clone(),
        py_of_json(py, &domain.value)?,
    ))
}

fn rules_of(rules: BTreeMap<String, (bool, bool)>) -> KindRules {
    rules
        .into_iter()
        .map(|(kind, (path, valued))| (kind, KindRule { path, valued }))
        .collect()
}

/// A normalized relative path ("." for the whole tree).
#[pyfunction]
pub(crate) fn check_path(path: &str) -> PyResult<String> {
    domains::check_path(path).map_err(domain_error)
}

/// The domain if it's well formed, with its path normalized.
#[pyfunction]
pub(crate) fn check_domain<'py>(
    py: Python<'py>,
    domain: DomainTuple<'py>,
    rules: BTreeMap<String, (bool, bool)>,
) -> PyResult<DomainTuple<'py>> {
    let checked = domains::check(domain_of(domain)?, &rules_of(rules)).map_err(domain_error)?;
    tuple_of(py, &checked)
}

/// A declaration as one line.
#[pyfunction]
pub(crate) fn domain_line(domain: DomainTuple<'_>) -> PyResult<String> {
    Ok(domains::to_line(&domain_of(domain)?))
}

/// Declarations from their lines.
#[pyfunction]
pub(crate) fn parse_domains<'py>(
    py: Python<'py>,
    text: &str,
    origin: &str,
    rules: BTreeMap<String, (bool, bool)>,
) -> PyResult<Vec<DomainTuple<'py>>> {
    let parsed = domains::parse(text, origin, &rules_of(rules)).map_err(domain_error)?;
    parsed.iter().map(|domain| tuple_of(py, domain)).collect()
}

/// Declarations as lines, sorted.
#[pyfunction]
pub(crate) fn dump_domains(domains: Vec<DomainTuple<'_>>) -> PyResult<String> {
    let domains = domains
        .into_iter()
        .map(domain_of)
        .collect::<PyResult<Vec<_>>>()?;
    Ok(domains::dump(&domains))
}

/// The equations the declarations give. `value_of(domain tuple)` gives a
/// domain's value; None: the declared one.
#[pyfunction]
#[pyo3(signature = (domains, value_of = None))]
pub(crate) fn configure<'py>(
    py: Python<'py>,
    domains: Vec<DomainTuple<'py>>,
    value_of: Option<Bound<'py, PyAny>>,
) -> PyResult<Vec<EquationTuple<'py>>> {
    let domains = domains
        .into_iter()
        .map(domain_of)
        .collect::<PyResult<Vec<_>>>()?;
    let equations = match value_of {
        None => domains::configure(&domains, &mut domains::declared_value)
            .map_err(|never| match never {})?,
        Some(value_of) => {
            domains::configure(&domains, &mut |domain: &Domain| -> PyResult<Value> {
                json_of(&value_of.call1((tuple_of(py, domain)?,))?, 0)
            })?
        }
    };
    equations
        .iter()
        .map(|e| {
            let candidates = e
                .candidates
                .iter()
                .map(|v| py_of_json(py, v))
                .collect::<PyResult<_>>()?;
            Ok((
                e.domain.clone(),
                e.kind.clone(),
                py_of_json(py, &e.value)?,
                candidates,
            ))
        })
        .collect()
}

/// The configuration's content id.
#[pyfunction]
pub(crate) fn configuration_id(equations: Vec<EquationTuple<'_>>) -> PyResult<String> {
    let equations = equations
        .into_iter()
        .map(|(domain, kind, value, candidates)| {
            Ok(Equation {
                domain,
                kind,
                value: json_of(&value, 0)?,
                candidates: candidates
                    .iter()
                    .map(|v| json_of(v, 0))
                    .collect::<PyResult<_>>()?,
            })
        })
        .collect::<PyResult<Vec<_>>>()?;
    Ok(domains::configuration_id(&equations).to_string())
}

/// A value typed on a command line.
#[pyfunction]
pub(crate) fn parse_value<'py>(py: Python<'py>, text: &str) -> PyResult<Bound<'py, PyAny>> {
    py_of_json(py, &domains::parse_value(text))
}
