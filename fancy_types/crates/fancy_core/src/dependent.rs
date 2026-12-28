//! Dependent graphs: what each thing should pin, so a change reaches
//! everything that uses it. The reasoning is in fancy_types/dependent.py.
//!
//! A node is a content hash and pins: names it uses, each pinned to a
//! version. Its digest is the hash of its content and every pinned version
//! (the names are only for finding what to re-pin). Nodes in a cycle pin a
//! component hash instead of each other's digests.

use std::collections::{BTreeMap, HashSet};

use serde_json::Value;

use crate::recipe::{self, Digest, Recipe};

pub type Name = String;

/// What a node pins: name -> version. Versions are any strings (a digest,
/// or a library's "1.26.4").
pub type Pins = BTreeMap<Name, String>;

/// A node's content and pins, as plain data.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Spec {
    pub content: Option<String>,
    pub depends: Pins,
}

pub type Nodes = BTreeMap<Name, Spec>;

/// The digest of content and pins: `{"content": content, "depends": the
/// pinned versions, sorted}`, as a value. A pin that's None is gone.
pub fn digest_of<'a>(
    content: Option<&str>,
    pins: impl IntoIterator<Item = Option<&'a str>>,
) -> Digest {
    let mut versions: Vec<&str> = pins.into_iter().flatten().collect();
    versions.sort_unstable();
    // The canonical JSON, written directly: keys in order, strings escaped
    // as serde_json escapes them.
    let mut out = Vec::with_capacity(32 + 70 * versions.len());
    out.extend_from_slice(b"{\"content\":");
    match content {
        Some(text) => serde_json::to_writer(&mut out, text).expect("a string writes"),
        None => out.extend_from_slice(b"null"),
    }
    out.extend_from_slice(b",\"depends\":[");
    for (at, version) in versions.iter().enumerate() {
        if at > 0 {
            out.push(b',');
        }
        serde_json::to_writer(&mut out, version).expect("a string writes");
    }
    out.extend_from_slice(b"]}");
    recipe::digest_of(Recipe::Fj1, recipe::VALUE, &out)
}

impl Spec {
    pub fn digest(&self) -> Digest {
        digest_of(
            self.content.as_deref(),
            self.depends.values().map(|pin| Some(pin.as_str())),
        )
    }
}

/// Tarjan's bookkeeping, by node position.
struct Tarjan {
    index: Vec<Option<usize>>,
    low: Vec<usize>,
    on_stack: Vec<bool>,
    stack: Vec<usize>,
    next_index: usize,
}

impl Tarjan {
    fn visit(&mut self, node: usize) {
        self.index[node] = Some(self.next_index);
        self.low[node] = self.next_index;
        self.next_index += 1;
        self.stack.push(node);
        self.on_stack[node] = true;
    }

    /// The component `node` roots, popped off the stack.
    fn pop_component(&mut self, node: usize) -> Vec<usize> {
        let mut members = Vec::new();
        loop {
            let member = self.stack.pop().expect("on the stack");
            self.on_stack[member] = false;
            members.push(member);
            if member == node {
                return members;
            }
        }
    }
}

/// The nodes grouped into strongly connected components (a cycle, or one
/// node), each after the components it uses: Tarjan's algorithm without
/// recursion, roots and uses visited in name order, members sorted.
pub fn components(nodes: &Nodes) -> Vec<Vec<Name>> {
    let names: Vec<&Name> = nodes.keys().collect();
    let place: BTreeMap<&str, usize> = names
        .iter()
        .enumerate()
        .map(|(at, name)| (name.as_str(), at))
        .collect();
    let uses: Vec<Vec<usize>> = nodes
        .values()
        .map(|spec| {
            spec.depends
                .keys()
                .filter_map(|used| place.get(used.as_str()).copied())
                .collect()
        })
        .collect();
    let mut tarjan = Tarjan {
        index: vec![None; names.len()],
        low: vec![0; names.len()],
        on_stack: vec![false; names.len()],
        stack: Vec::new(),
        next_index: 0,
    };
    let mut found = Vec::new();
    for root in 0..names.len() {
        if tarjan.index[root].is_some() {
            continue;
        }
        tarjan.visit(root);
        let mut work = vec![(root, 0usize)];
        while let Some((node, next_use)) = work.last_mut() {
            let node = *node;
            if let Some(&used) = uses[node].get(*next_use) {
                *next_use += 1;
                match tarjan.index[used] {
                    None => {
                        tarjan.visit(used);
                        work.push((used, 0));
                    }
                    Some(seen) if tarjan.on_stack[used] => {
                        tarjan.low[node] = tarjan.low[node].min(seen);
                    }
                    Some(_) => {}
                }
                continue;
            }
            work.pop();
            if let Some(&(parent, _)) = work.last() {
                tarjan.low[parent] = tarjan.low[parent].min(tarjan.low[node]);
            }
            if Some(tarjan.low[node]) == tarjan.index[node] {
                let mut members: Vec<Name> = tarjan
                    .pop_component(node)
                    .into_iter()
                    .map(|at| names[at].clone())
                    .collect();
                members.sort();
                found.push(members);
            }
        }
    }
    found
}

/// Whether a component is a cycle: more than one member, or one that
/// pins itself.
pub fn cyclic(nodes: &Nodes, members: &[Name]) -> bool {
    members.len() > 1 || nodes[&members[0]].depends.contains_key(&members[0])
}

/// Every name, each after the ones it uses (cycles kept together).
pub fn dependency_order(nodes: &Nodes) -> Vec<Name> {
    components(nodes).into_iter().flatten().collect()
}

/// Versions known so far: a name mapped to None is gone.
pub type Current = BTreeMap<Name, Option<String>>;

/// The version a pin should have: `current`'s, if it names it.
fn pin_now<'a>(current: &'a Current, name: &str, pin: &'a str) -> Option<&'a str> {
    match current.get(name) {
        Some(known) => known.as_deref(),
        None => Some(pin),
    }
}

/// One hash for a cycle: every member's content and outside pins.
pub fn component_hash(nodes: &Nodes, members: &[Name], current: &Current) -> Digest {
    let inside: HashSet<&str> = members.iter().map(String::as_str).collect();
    let mut digests: Vec<String> = members
        .iter()
        .map(|name| {
            let spec = &nodes[name];
            let outside = spec
                .depends
                .iter()
                .filter(|(used, _)| !inside.contains(used.as_str()))
                .map(|(used, pin)| pin_now(current, used, pin));
            digest_of(spec.content.as_deref(), outside).to_string()
        })
        .collect();
    digests.sort();
    recipe::hash_value(recipe::VALUE, &Value::from(digests))
}

/// What every node should be. Its content stays; each pin on another node
/// is set to that node's planned digest (or, inside a cycle, the cycle's
/// component hash); each pin on an `external` name is set to that version,
/// or dropped if it's None. Pins on names in neither are kept. In plan
/// order: each after what it uses.
pub fn plan(nodes: &Nodes, external: &Current) -> Vec<(Name, Spec)> {
    let mut current = external.clone();
    let mut planned = Vec::new();
    for members in components(nodes) {
        let is_cycle = cyclic(nodes, &members);
        let shared = if is_cycle {
            component_hash(nodes, &members, &current).to_string()
        } else {
            String::new()
        };
        let inside: HashSet<&str> = members.iter().map(String::as_str).collect();
        for name in &members {
            let spec = &nodes[name];
            let depends = spec
                .depends
                .iter()
                .filter_map(|(used, pin)| {
                    let version = if is_cycle && inside.contains(used.as_str()) {
                        Some(shared.as_str())
                    } else {
                        pin_now(&current, used, pin)
                    };
                    version.map(|version| (used.clone(), version.to_string()))
                })
                .collect();
            planned.push((
                name.clone(),
                Spec {
                    content: spec.content.clone(),
                    depends,
                },
            ));
        }
        for (name, spec) in &planned[planned.len() - members.len()..] {
            current.insert(name.clone(), Some(spec.digest().to_string()));
        }
    }
    planned
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn node(content: &str, depends: &[(&str, &str)]) -> Spec {
        Spec {
            content: Some(content.to_string()),
            depends: depends
                .iter()
                .map(|(n, p)| (n.to_string(), p.to_string()))
                .collect(),
        }
    }

    fn nodes(pairs: &[(&str, Spec)]) -> Nodes {
        pairs
            .iter()
            .map(|(n, s)| (n.to_string(), s.clone()))
            .collect()
    }

    #[test]
    fn components_come_after_what_they_use() {
        let graph = nodes(&[
            ("a", node("A", &[("b", "?")])),
            ("b", node("B", &[("c", "?"), ("a", "?")])),
            ("c", node("C", &[("numpy", "1.26")])),
            ("d", node("D", &[("d", "?")])),
        ]);
        assert_eq!(
            components(&graph),
            vec![vec!["c"], vec!["a", "b"], vec!["d"]]
        );
        assert!(cyclic(&graph, &["a".into(), "b".into()]));
        assert!(cyclic(&graph, &["d".into()]));
        assert!(!cyclic(&graph, &["c".into()]));
        assert_eq!(dependency_order(&graph), ["c", "a", "b", "d"]);
    }

    #[test]
    fn a_plan_pins_digests_and_component_hashes() {
        let graph = nodes(&[
            ("f", node("F", &[("g", "old"), ("numpy", "1.25")])),
            ("g", node("G", &[])),
            ("x", node("X", &[("y", "?")])),
            ("y", node("Y", &[("x", "?"), ("gone", "1")])),
        ]);
        let external: Current = [
            ("numpy".to_string(), Some("1.26".to_string())),
            ("gone".to_string(), None),
        ]
        .into();
        let planned: Nodes = plan(&graph, &external).into_iter().collect();
        let order: Vec<Name> = plan(&graph, &external)
            .into_iter()
            .map(|(name, _)| name)
            .collect();
        assert_eq!(order, ["g", "f", "x", "y"]);
        assert_eq!(planned["f"].depends["g"], graph["g"].digest().to_string());
        assert_eq!(planned["f"].depends["numpy"], "1.26");
        assert_eq!(planned["x"].depends["y"], planned["y"].depends["x"]);
        assert!(!planned["y"].depends.contains_key("gone"));
        let again: Nodes = plan(&planned, &external).into_iter().collect();
        assert_eq!(again, planned);
    }

    #[test]
    fn a_long_chain_needs_no_recursion() {
        let graph: Nodes = (0..100_000)
            .map(|i| {
                (
                    format!("n{i:06}"),
                    node("c", &[(&format!("n{:06}", i + 1), "?")]),
                )
            })
            .collect();
        let started = std::time::Instant::now();
        let order = components(&graph);
        assert_eq!(order.len(), 100_000);
        assert_eq!(order[0], vec!["n099999"]);
        plan(&graph, &Current::new());
        assert!(started.elapsed().as_secs() < 2, "{:?}", started.elapsed());
    }

    #[test]
    fn digests_are_of_the_canonical_value() {
        for (content, pins) in [
            (None, vec![]),
            (Some("c\"\u{1}é"), vec![Some("b"), None, Some("a")]),
            (Some(""), vec![Some("\\")]),
        ] {
            let mut sorted: Vec<&str> = pins.iter().flatten().copied().collect();
            sorted.sort();
            let expected = recipe::hash_value(
                recipe::VALUE,
                &json!({"content": content, "depends": sorted}),
            );
            assert_eq!(digest_of(content, pins), expected);
        }
    }

    #[test]
    fn empty() {
        assert!(components(&Nodes::new()).is_empty());
        assert!(plan(&Nodes::new(), &Current::new()).is_empty());
        let digest = digest_of(None, []);
        assert_eq!(
            digest,
            recipe::hash_value(recipe::VALUE, &json!({"content": null, "depends": []}))
        );
    }
}
