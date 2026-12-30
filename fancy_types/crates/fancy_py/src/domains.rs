//! The core's domain rules. Domains, equations and kind rules are read by
//! attribute (a `Domain`, an `Equation`, `KIND_RULES`: {kind: KindRule});
//! domains come back as (name, kind, path, source, value) and equations as
//! (domain, kind, value, candidates), for Python to wrap. Errors are
//! ValueErrors.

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

/// A domain, from anything with its fields.
fn domain_of(domain: &Bound<'_, PyAny>) -> PyResult<Domain> {
    Ok(Domain {
        name: domain.getattr("name")?.extract()?,
        kind: domain.getattr("kind")?.extract()?,
        path: domain.getattr("path")?.extract()?,
        source: domain.getattr("source")?.extract()?,
        value: json_of(&domain.getattr("value")?, 0)?,
    })
}

fn domains_of(domains: &Bound<'_, PyAny>) -> PyResult<Vec<Domain>> {
    domains
        .try_iter()?
        .map(|domain| domain_of(&domain?))
        .collect()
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

/// The kind rules, from {kind: anything with `path` and `valued`}.
fn rules_of(rules: &Bound<'_, PyAny>) -> PyResult<KindRules> {
    let mut found = KindRules::new();
    for item in rules.call_method0("items")?.try_iter()? {
        let (kind, rule): (String, Bound<'_, PyAny>) = item?.extract()?;
        let path = rule.getattr("path")?.extract()?;
        let valued = rule.getattr("valued")?.extract()?;
        found.insert(kind, KindRule { path, valued });
    }
    Ok(found)
}

/// A normalized relative path ("." for the whole tree).
#[pyfunction]
pub(crate) fn check_domain_path(path: &str) -> PyResult<String> {
    domains::check_domain_path(path).map_err(domain_error)
}

/// The domain if it's well formed, with its path normalized.
#[pyfunction]
pub(crate) fn check_domain<'py>(
    py: Python<'py>,
    domain: &Bound<'py, PyAny>,
    rules: &Bound<'py, PyAny>,
) -> PyResult<DomainTuple<'py>> {
    let checked =
        domains::check_domain(domain_of(domain)?, &rules_of(rules)?).map_err(domain_error)?;
    tuple_of(py, &checked)
}

/// A declaration as one line.
#[pyfunction]
pub(crate) fn domain_line(domain: &Bound<'_, PyAny>) -> PyResult<String> {
    Ok(domains::domain_line(&domain_of(domain)?))
}

/// Declarations from their lines.
#[pyfunction]
pub(crate) fn parse_domains<'py>(
    py: Python<'py>,
    text: &str,
    origin: &str,
    rules: &Bound<'py, PyAny>,
) -> PyResult<Vec<DomainTuple<'py>>> {
    let parsed = domains::parse_domains(text, origin, &rules_of(rules)?).map_err(domain_error)?;
    parsed.iter().map(|domain| tuple_of(py, domain)).collect()
}

/// Declarations as lines, sorted.
#[pyfunction]
pub(crate) fn dump_domains(domains: &Bound<'_, PyAny>) -> PyResult<String> {
    Ok(domains::dump_domains(&domains_of(domains)?))
}

/// The equations the declarations give. `value_of(domain tuple)` gives a
/// domain's value; None: the declared one.
#[pyfunction]
#[pyo3(signature = (domains, value_of = None))]
pub(crate) fn configure<'py>(
    py: Python<'py>,
    domains: &Bound<'py, PyAny>,
    value_of: Option<Bound<'py, PyAny>>,
) -> PyResult<Vec<EquationTuple<'py>>> {
    let domains = domains_of(domains)?;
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
pub(crate) fn configuration_id(equations: &Bound<'_, PyAny>) -> PyResult<String> {
    let equations = equations
        .try_iter()?
        .map(|equation| {
            let equation = equation?;
            Ok(Equation {
                domain: equation.getattr("domain")?.extract()?,
                kind: equation.getattr("kind")?.extract()?,
                value: json_of(&equation.getattr("value")?, 0)?,
                candidates: equation
                    .getattr("candidates")?
                    .try_iter()?
                    .map(|v| json_of(&v?, 0))
                    .collect::<PyResult<_>>()?,
            })
        })
        .collect::<PyResult<Vec<_>>>()?;
    Ok(domains::configuration_id(&equations).to_string())
}

/// A value typed on a command line.
#[pyfunction]
pub(crate) fn parse_declared_value<'py>(
    py: Python<'py>,
    text: &str,
) -> PyResult<Bound<'py, PyAny>> {
    py_of_json(py, &domains::parse_declared_value(text))
}
