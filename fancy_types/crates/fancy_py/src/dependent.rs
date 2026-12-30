//! The core's dependent graph functions. Nodes cross as a mapping of name
//! -> anything with `content` and `depends` (a Dependent, a Spec); a plan
//! comes back as (content, {name: version}).

use std::collections::BTreeMap;

use fancy_core::dependent::{self, CurrentHashes, NodeSpec, Nodes};
use pyo3::prelude::*;

type NodeTuple = (Option<String>, BTreeMap<String, String>);

/// Nodes as the core takes them, read by attribute.
fn nodes_of(nodes: &Bound<'_, PyAny>) -> PyResult<Nodes> {
    let mut found = Nodes::new();
    for item in nodes.call_method0("items")?.try_iter()? {
        let (name, node): (String, Bound<'_, PyAny>) = item?.extract()?;
        let content = node.getattr("content")?.extract()?;
        let depends = node.getattr("depends")?.extract()?;
        found.insert(name, NodeSpec { content, depends });
    }
    Ok(found)
}

/// The hash of content and pins (None pins are gone).
#[pyfunction]
pub(crate) fn hash_of_node(content: Option<String>, pins: Vec<Option<String>>) -> String {
    dependent::hash_of_node(content.as_deref(), pins.iter().map(Option::as_deref)).to_string()
}

/// The nodes in strongly connected components, each after what it uses.
#[pyfunction]
pub(crate) fn find_components(nodes: &Bound<'_, PyAny>) -> PyResult<Vec<Vec<String>>> {
    Ok(dependent::find_components(&nodes_of(nodes)?))
}

/// One hash for a cycle: every member's content and outside pins.
#[pyfunction]
pub(crate) fn component_hash(
    nodes: &Bound<'_, PyAny>,
    members: Vec<String>,
    current: CurrentHashes,
) -> PyResult<String> {
    Ok(dependent::component_hash(&nodes_of(nodes)?, &members, &current).to_string())
}

/// What every node should be, in plan order (see
/// fancy_types.dependent.plan).
#[pyfunction]
pub(crate) fn plan_updates(
    nodes: &Bound<'_, PyAny>,
    external: CurrentHashes,
) -> PyResult<Vec<(String, NodeTuple)>> {
    Ok(dependent::plan_updates(&nodes_of(nodes)?, &external)
        .into_iter()
        .map(|(name, spec)| (name, (spec.content, spec.depends)))
        .collect())
}
