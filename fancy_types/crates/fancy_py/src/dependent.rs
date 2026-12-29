//! The core's dependent graph functions. Nodes cross as a mapping of name
//! -> anything with `content` and `depends` (a Dependent, a Spec); a plan
//! comes back as (content, {name: version}).

use std::collections::BTreeMap;

use fancy_core::dependent::{self, Current, Nodes, Spec};
use pyo3::prelude::*;

type NodeTuple = (Option<String>, BTreeMap<String, String>);

/// Nodes as the core takes them, read by attribute.
fn nodes_of(nodes: &Bound<'_, PyAny>) -> PyResult<Nodes> {
    let mut found = Nodes::new();
    for item in nodes.call_method0("items")?.try_iter()? {
        let (name, node): (String, Bound<'_, PyAny>) = item?.extract()?;
        let content = node.getattr("content")?.extract()?;
        let depends = node.getattr("depends")?.extract()?;
        found.insert(name, Spec { content, depends });
    }
    Ok(found)
}

/// The hash of content and pins (None pins are gone).
#[pyfunction]
pub(crate) fn hash_of(content: Option<String>, pins: Vec<Option<String>>) -> String {
    dependent::hash_of(content.as_deref(), pins.iter().map(Option::as_deref)).to_string()
}

/// The nodes in strongly connected components, each after what it uses.
#[pyfunction]
pub(crate) fn components(nodes: &Bound<'_, PyAny>) -> PyResult<Vec<Vec<String>>> {
    Ok(dependent::components(&nodes_of(nodes)?))
}

/// One hash for a cycle: every member's content and outside pins.
#[pyfunction]
pub(crate) fn component_hash(
    nodes: &Bound<'_, PyAny>,
    members: Vec<String>,
    current: Current,
) -> PyResult<String> {
    Ok(dependent::component_hash(&nodes_of(nodes)?, &members, &current).to_string())
}

/// What every node should be, in plan order (see
/// fancy_types.dependent.plan).
#[pyfunction]
pub(crate) fn plan(
    nodes: &Bound<'_, PyAny>,
    external: Current,
) -> PyResult<Vec<(String, NodeTuple)>> {
    Ok(dependent::plan(&nodes_of(nodes)?, &external)
        .into_iter()
        .map(|(name, spec)| (name, (spec.content, spec.depends)))
        .collect())
}
