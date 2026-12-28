//! The core's dependent graph functions. Nodes cross as a dict of name ->
//! (content, {name: version}).

use std::collections::BTreeMap;

use fancy_core::dependent::{self, Current, Nodes, Spec};
use pyo3::prelude::*;

type NodeTuple = (Option<String>, BTreeMap<String, String>);

fn nodes_of(nodes: BTreeMap<String, NodeTuple>) -> Nodes {
    nodes
        .into_iter()
        .map(|(name, (content, depends))| (name, Spec { content, depends }))
        .collect()
}

/// The digest of content and pins (None pins are gone).
#[pyfunction]
pub(crate) fn digest_of(content: Option<String>, pins: Vec<Option<String>>) -> String {
    dependent::digest_of(content.as_deref(), pins.iter().map(Option::as_deref)).to_string()
}

/// The nodes in strongly connected components, each after what it uses.
#[pyfunction]
pub(crate) fn components(nodes: BTreeMap<String, NodeTuple>) -> Vec<Vec<String>> {
    dependent::components(&nodes_of(nodes))
}

/// One hash for a cycle: every member's content and outside pins.
#[pyfunction]
pub(crate) fn component_hash(
    nodes: BTreeMap<String, NodeTuple>,
    members: Vec<String>,
    current: Current,
) -> String {
    dependent::component_hash(&nodes_of(nodes), &members, &current).to_string()
}

/// What every node should be, in plan order (see
/// fancy_types.dependent.plan).
#[pyfunction]
pub(crate) fn plan(
    nodes: BTreeMap<String, NodeTuple>,
    external: Current,
) -> Vec<(String, NodeTuple)> {
    dependent::plan(&nodes_of(nodes), &external)
        .into_iter()
        .map(|(name, spec)| (name, (spec.content, spec.depends)))
        .collect()
}
