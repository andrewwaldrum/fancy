//! Value: a persistent JSON-like value, and the edits `Value` makes to it.
//!
//! Lists are RRB vectors and maps are B-trees from `imbl`. A clone is a
//! pointer copy; an edit to an owned value copies only the nodes on its
//! path that are shared. So a log's checkpoints and snapshots cost nothing,
//! and comparing two states that share most of their nodes skips the
//! shared ones.
//!
//! Equality is canonical: `1`, `1.0` and `true` are three values, and so
//! are `0.0` and `-0.0`. Sets hold scalars (null, bool, number, string);
//! they aren't JSON, so a value holding one has no canonical encoding.

use std::cmp::Ordering;
use std::fmt;
use std::sync::Arc;

use imbl::{OrdMap, OrdSet, Vector};

use crate::change::{Change, ClockOrder};
use crate::log::Rules;
use crate::recipe::{self, Hash, Kind, MAX_DEPTH, Recipe};

// region: the value

#[derive(Clone)]
pub enum Value {
    Null,
    Bool(bool),
    /// An integer in i64.
    Int(i64),
    /// An integer past i64::MAX, in u64.
    UInt(u64),
    /// A finite float.
    Float(f64),
    Str(Arc<str>),
    List(Vector<Value>),
    Map(OrdMap<Arc<str>, Value>),
    Set(OrdSet<Value>),
}

impl Value {
    pub fn int(n: i128) -> Result<Value, EditError> {
        if let Ok(small) = i64::try_from(n) {
            Ok(Value::Int(small))
        } else if let Ok(large) = u64::try_from(n) {
            Ok(Value::UInt(large))
        } else {
            Err(EditError::new(
                Problem::Overflow,
                format!("integer out of range (i64 or u64): {n}"),
            ))
        }
    }

    pub fn str(text: &str) -> Value {
        Value::Str(text.into())
    }

    pub fn empty_map() -> Value {
        Value::Map(OrdMap::new())
    }

    /// The name of its type, as Python calls it.
    pub fn type_name(&self) -> &'static str {
        match self {
            Value::Null => "NoneType",
            Value::Bool(_) => "bool",
            Value::Int(_) | Value::UInt(_) => "int",
            Value::Float(_) => "float",
            Value::Str(_) => "str",
            Value::List(_) => "list",
            Value::Map(_) => "dict",
            Value::Set(_) => "set",
        }
    }

    pub fn is_scalar(&self) -> bool {
        !matches!(self, Value::List(_) | Value::Map(_) | Value::Set(_))
    }

    /// Items in a list, entries in a map or set; None for a scalar.
    pub fn size(&self) -> Option<usize> {
        match self {
            Value::List(items) => Some(items.len()),
            Value::Map(entries) => Some(entries.len()),
            Value::Set(members) => Some(members.len()),
            _ => None,
        }
    }

    fn rank(&self) -> u8 {
        match self {
            Value::Null => 0,
            Value::Bool(_) => 1,
            Value::Int(_) | Value::UInt(_) => 2,
            Value::Float(_) => 3,
            Value::Str(_) => 4,
            Value::List(_) => 5,
            Value::Map(_) => 6,
            Value::Set(_) => 7,
        }
    }

    fn as_i128(&self) -> Option<i128> {
        match self {
            Value::Int(n) => Some(i128::from(*n)),
            Value::UInt(n) => Some(i128::from(*n)),
            _ => None,
        }
    }
}

impl PartialEq for Value {
    fn eq(&self, other: &Self) -> bool {
        match (self, other) {
            (Value::List(a), Value::List(b)) => a.ptr_eq(b) || a == b,
            (Value::Map(a), Value::Map(b)) => a == b,
            (Value::Set(a), Value::Set(b)) => a.ptr_eq(b) || a == b,
            _ => self.cmp(other) == Ordering::Equal,
        }
    }
}

impl Eq for Value {}

impl Ord for Value {
    fn cmp(&self, other: &Self) -> Ordering {
        match (self, other) {
            (Value::Null, Value::Null) => Ordering::Equal,
            (Value::Bool(a), Value::Bool(b)) => a.cmp(b),
            (Value::Float(a), Value::Float(b)) => a.total_cmp(b),
            (Value::Str(a), Value::Str(b)) => a.cmp(b),
            (Value::List(a), Value::List(b)) => a.cmp(b),
            (Value::Map(a), Value::Map(b)) => a.iter().cmp(b.iter()),
            (Value::Set(a), Value::Set(b)) => a.iter().cmp(b.iter()),
            (a, b) => match (a.as_i128(), b.as_i128()) {
                (Some(x), Some(y)) => x.cmp(&y),
                _ => a.rank().cmp(&b.rank()),
            },
        }
    }
}

impl PartialOrd for Value {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl fmt::Debug for Value {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match canonical_of(self) {
            Ok(bytes) => f.write_str(&String::from_utf8_lossy(&bytes)),
            Err(_) => write!(f, "<{} of {:?} items>", self.type_name(), self.size()),
        }
    }
}

// endregion

// region: JSON in and out

/// The value of a `serde_json` value.
pub fn value_of_serde(value: &serde_json::Value) -> Value {
    match value {
        serde_json::Value::Null => Value::Null,
        serde_json::Value::Bool(flag) => Value::Bool(*flag),
        serde_json::Value::Number(number) => {
            if let Some(n) = number.as_i64() {
                Value::Int(n)
            } else if let Some(n) = number.as_u64() {
                Value::UInt(n)
            } else {
                Value::Float(number.as_f64().expect("serde_json numbers are finite"))
            }
        }
        serde_json::Value::String(text) => Value::str(text),
        serde_json::Value::Array(items) => Value::List(items.iter().map(value_of_serde).collect()),
        serde_json::Value::Object(entries) => Value::Map(
            entries
                .iter()
                .map(|(k, v)| (Arc::from(k.as_str()), value_of_serde(v)))
                .collect(),
        ),
    }
}

/// The value of JSON bytes (an edit's payload).
pub fn value_of_json(bytes: &[u8]) -> Result<Value, EditError> {
    serde_json::from_slice::<serde_json::Value>(bytes)
        .map(|value| value_of_serde(&value))
        .map_err(|error| EditError::new(Problem::Value, format!("not JSON: {error}")))
}

/// The canonical JSON of a value: what `recipe::canonical_json` makes of
/// the same value. Refuses sets, and nesting past `MAX_DEPTH`.
pub fn canonical_of(value: &Value) -> Result<Vec<u8>, EditError> {
    let mut out = Vec::new();
    write_canonical(value, &mut out, 0)?;
    Ok(out)
}

fn write_canonical(value: &Value, out: &mut Vec<u8>, depth: usize) -> Result<(), EditError> {
    let nested = || {
        if depth + 1 > MAX_DEPTH {
            Err(EditError::new(
                Problem::Value,
                format!("nested deeper than {MAX_DEPTH} lists and dicts"),
            ))
        } else {
            Ok(())
        }
    };
    match value {
        Value::Null => out.extend_from_slice(b"null"),
        Value::Bool(true) => out.extend_from_slice(b"true"),
        Value::Bool(false) => out.extend_from_slice(b"false"),
        Value::Int(n) => out.extend_from_slice(n.to_string().as_bytes()),
        Value::UInt(n) => out.extend_from_slice(n.to_string().as_bytes()),
        Value::Float(x) => {
            let number = serde_json::Number::from_f64(*x).ok_or_else(|| {
                EditError::new(Problem::Value, format!("no canonical form for {x}"))
            })?;
            serde_json::to_writer(&mut *out, &number).expect("a number writes");
        }
        Value::Str(text) => serde_json::to_writer(&mut *out, &**text).expect("a string writes"),
        Value::List(items) => {
            nested()?;
            out.push(b'[');
            for (at, item) in items.iter().enumerate() {
                if at > 0 {
                    out.push(b',');
                }
                write_canonical(item, out, depth + 1)?;
            }
            out.push(b']');
        }
        Value::Map(entries) => {
            nested()?;
            out.push(b'{');
            for (at, (key, item)) in entries.iter().enumerate() {
                if at > 0 {
                    out.push(b',');
                }
                serde_json::to_writer(&mut *out, &**key).expect("a key writes");
                out.push(b':');
                write_canonical(item, out, depth + 1)?;
            }
            out.push(b'}');
        }
        Value::Set(_) => {
            return Err(EditError::new(
                Problem::Type,
                "a set has no JSON form".to_string(),
            ));
        }
    }
    Ok(())
}

/// The hash of a value of some kind (recipe fj1).
pub fn hash_of_value(kind: Kind, value: &Value) -> Result<Hash, EditError> {
    Ok(recipe::hash_of_body(
        Recipe::Fj1,
        kind,
        &canonical_of(value)?,
    ))
}

// endregion

// region: edits

/// What went wrong with an edit, as Python would raise it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Problem {
    Type,
    Index,
    Value,
    Overflow,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct EditError {
    pub problem: Problem,
    pub message: String,
}

impl EditError {
    pub fn new(problem: Problem, message: String) -> Self {
        EditError { problem, message }
    }
}

impl fmt::Display for EditError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.message)
    }
}

impl std::error::Error for EditError {}

/// One of `Value`'s edits.
#[derive(Clone, Debug, PartialEq)]
pub enum Edit {
    /// Adds a number to a number.
    Increment(Value),
    /// Sets a map key or list index.
    SetItem(Value, Value),
    Append(Value),
    /// Adds a scalar to a set.
    Add(Value),
    /// Sets the value at a path, making missing maps on the way; an empty
    /// path replaces the whole value.
    SetIn(Vec<Value>, Value),
    /// Removes the value at a path; a missing map key changes nothing.
    DeleteIn(Vec<Value>),
}

fn type_error(message: String) -> EditError {
    EditError::new(Problem::Type, message)
}

/// Reads an edit from its payload: a JSON list, `["set_in", path, value]`.
pub fn edit_of_payload(payload: &[u8]) -> Result<Edit, EditError> {
    let Value::List(parts) = value_of_json(payload)? else {
        return Err(EditError::new(
            Problem::Value,
            "an edit is a JSON list".to_string(),
        ));
    };
    let mut parts = parts.into_iter();
    let Some(Value::Str(kind)) = parts.next() else {
        return Err(EditError::new(
            Problem::Value,
            "an edit starts with its kind".to_string(),
        ));
    };
    let mut arg = || {
        parts
            .next()
            .ok_or_else(|| type_error(format!("{kind} is missing an argument")))
    };
    let path_of = |value: Value| match value {
        Value::List(keys) => Ok(keys.into_iter().collect()),
        other => Err(type_error(format!(
            "a path is a list, not {}",
            other.type_name()
        ))),
    };
    Ok(match &*kind {
        "increment" => Edit::Increment(arg()?),
        "set_item" => Edit::SetItem(arg()?, arg()?),
        "append" => Edit::Append(arg()?),
        "add" => Edit::Add(arg()?),
        "set_in" => Edit::SetIn(path_of(arg()?)?, arg()?),
        "delete_in" => Edit::DeleteIn(path_of(arg()?)?),
        other => {
            return Err(EditError::new(
                Problem::Value,
                format!("Unknown edit: {other:?}"),
            ));
        }
    })
}

/// A list position from an index, Python's way (negative counts from the
/// end).
fn position_of(index: &Value, len: usize) -> Result<usize, EditError> {
    let Some(n) = index.as_i128() else {
        return Err(type_error(format!(
            "list indices must be integers, not {}",
            index.type_name()
        )));
    };
    let at = if n < 0 { n + len as i128 } else { n };
    if at < 0 || at >= len as i128 {
        return Err(EditError::new(
            Problem::Index,
            "list index out of range".to_string(),
        ));
    }
    Ok(at as usize)
}

fn key_of(key: &Value) -> Result<Arc<str>, EditError> {
    match key {
        Value::Str(text) => Ok(text.clone()),
        other => Err(type_error(format!(
            "this codec requires string dict keys, not {}",
            other.type_name()
        ))),
    }
}

/// Applies one edit to a value it owns, changing only what the edit
/// touches.
pub fn apply_edit(state: Value, edit: &Edit) -> Result<Value, EditError> {
    match edit {
        Edit::Increment(amount) => increment(&state, amount),
        Edit::SetIn(path, value) => {
            if path.is_empty() {
                return Ok(value.clone());
            }
            let mut state = state;
            set_in(&mut state, path, value.clone())?;
            Ok(state)
        }
        Edit::DeleteIn(path) => {
            let mut state = state;
            if let Some((last, outer)) = path.split_last() {
                delete_in(&mut state, outer, last)?;
            } else {
                return Err(type_error("delete_in needs a path".to_string()));
            }
            Ok(state)
        }
        Edit::SetItem(key, value) => {
            let mut state = state;
            set_item(&mut state, key, value.clone())?;
            Ok(state)
        }
        Edit::Append(item) => match state {
            Value::List(mut items) => {
                items.push_back(item.clone());
                Ok(Value::List(items))
            }
            other => Err(type_error(format!(
                "'{}' object has no attribute 'append'",
                other.type_name()
            ))),
        },
        Edit::Add(member) => match state {
            Value::Set(mut members) => {
                if !member.is_scalar() {
                    return Err(type_error(format!(
                        "unhashable type: '{}'",
                        member.type_name()
                    )));
                }
                members.insert(member.clone());
                Ok(Value::Set(members))
            }
            other => Err(type_error(format!(
                "'{}' object has no attribute 'add'",
                other.type_name()
            ))),
        },
    }
}

fn increment(state: &Value, amount: &Value) -> Result<Value, EditError> {
    match (state, amount) {
        (Value::Float(a), Value::Float(b)) => Ok(Value::Float(a + b)),
        (Value::Float(a), b) | (b, Value::Float(a)) if b.as_i128().is_some() => {
            Ok(Value::Float(a + b.as_i128().expect("an int") as f64))
        }
        (a, b) => match (a.as_i128(), b.as_i128()) {
            (Some(x), Some(y)) => Value::int(x + y),
            _ => Err(type_error(format!(
                "unsupported operand type(s) for +: '{}' and '{}'",
                a.type_name(),
                b.type_name()
            ))),
        },
    }
}

fn set_item(target: &mut Value, key: &Value, value: Value) -> Result<(), EditError> {
    match target {
        Value::Map(entries) => {
            entries.insert(key_of(key)?, value);
            Ok(())
        }
        Value::List(items) => {
            let at = position_of(key, items.len())?;
            items.set(at, value);
            Ok(())
        }
        other => Err(type_error(format!(
            "'{}' object does not support item assignment",
            other.type_name()
        ))),
    }
}

/// The value one step in from `target` along a path, made a map if it's
/// a missing map key.
fn step_in<'a>(target: &'a mut Value, key: &Value) -> Result<&'a mut Value, EditError> {
    match target {
        Value::List(items) => {
            let at = position_of(key, items.len())?;
            Ok(items.get_mut(at).expect("in range"))
        }
        Value::Map(entries) => Ok(entries.entry(key_of(key)?).or_insert_with(Value::empty_map)),
        other => Err(type_error(format!(
            "'{}' object has no attribute 'get'",
            other.type_name()
        ))),
    }
}

fn set_in(state: &mut Value, path: &[Value], value: Value) -> Result<(), EditError> {
    let (last, outer) = path.split_last().expect("a path");
    let mut target = state;
    for key in outer {
        target = step_in(target, key)?;
    }
    set_item(target, last, value)
}

fn delete_in(state: &mut Value, outer: &[Value], last: &Value) -> Result<(), EditError> {
    let mut target = state;
    for key in outer {
        target = match target {
            Value::Map(entries) => match entries.get_mut(&*key_of(key)?) {
                Some(inner) => inner,
                None => return Ok(()),
            },
            Value::List(items) => {
                let at = position_of(key, items.len())?;
                items.get_mut(at).expect("in range")
            }
            other => {
                return Err(type_error(format!(
                    "'{}' object is not subscriptable",
                    other.type_name()
                )));
            }
        };
    }
    match target {
        Value::Map(entries) => {
            entries.remove(&*key_of(last)?);
            Ok(())
        }
        Value::List(items) => {
            let at = position_of(last, items.len())?;
            items.remove(at);
            Ok(())
        }
        other => Err(type_error(format!(
            "'{}' object doesn't support item deletion",
            other.type_name()
        ))),
    }
}

// endregion

// region: writing an edit

/// An edit, as its JSON, to write against `state`: each negative list
/// index on its path made the position it means now, so that replayed
/// after another replica's changes it still names the same item. Only the
/// path is read, so it costs what the path does. Anything else, a
/// malformed edit too, comes back as it is: applying it refuses what's
/// wrong.
pub fn edit_to_write(state: &Value, mut edit: serde_json::Value) -> serde_json::Value {
    let Some(parts) = edit.as_array_mut() else {
        return edit;
    };
    let kind = parts.first().and_then(serde_json::Value::as_str);
    let (one_key, a_path) = (
        kind == Some("set_item"),
        matches!(kind, Some("set_in" | "delete_in")),
    );
    match parts.get_mut(1) {
        Some(key) if one_key => fix_positions(state, std::slice::from_mut(key)),
        Some(serde_json::Value::Array(path)) if a_path => fix_positions(state, path),
        _ => {}
    }
    edit
}

/// Makes each negative list index a path reaches in `state` a position.
/// An index out of range, or a key past what `state` holds, is left for
/// the edit to refuse or make.
fn fix_positions(state: &Value, path: &mut [serde_json::Value]) {
    let mut target = Some(state);
    for key in path {
        target = match (target, key.as_i64()) {
            (Some(Value::List(items)), Some(n)) => {
                let at = if n < 0 { n + items.len() as i64 } else { n };
                let item = usize::try_from(at).ok().and_then(|at| items.get(at));
                if n < 0 && item.is_some() {
                    *key = serde_json::Value::from(at);
                }
                item
            }
            (Some(Value::Map(entries)), _) => key.as_str().and_then(|name| entries.get(name)),
            _ => None,
        };
    }
}

// endregion

// region: rules

/// The state after a change whose payload is an edit.
pub fn step_value(state: Value, change: &Change) -> Result<Value, EditError> {
    apply_edit(state, &edit_of_payload(change.payload())?)
}

/// A log's rules for a Value: changes sort by (clock, replica), edits are
/// applied natively, and a snapshot is a clone, which shares every node.
pub struct ValueRules;

impl Rules for ValueRules {
    type State = Value;
    type Key = ClockOrder;
    type Error = EditError;

    fn order_key(&self, change: &Change) -> Result<ClockOrder, EditError> {
        Ok(ClockOrder::of_change(change))
    }

    fn hash_undone_by(&self, _change: &Change) -> Result<Option<Hash>, EditError> {
        Ok(None)
    }

    fn step_state(&self, state: Value, change: &Change) -> Result<Value, EditError> {
        step_value(state, change)
    }

    fn snapshot_state(&self, state: &Value) -> Result<Value, EditError> {
        Ok(state.clone())
    }
}

// endregion

#[cfg(test)]
mod tests {
    use super::*;

    fn json(text: &str) -> Value {
        value_of_json(text.as_bytes()).unwrap()
    }

    fn edit(state: &str, payload: &str) -> Result<Value, EditError> {
        apply_edit(json(state), &edit_of_payload(payload.as_bytes())?)
    }

    fn text(value: &Value) -> String {
        String::from_utf8(canonical_of(value).unwrap()).unwrap()
    }

    #[test]
    fn canonical_matches_the_recipe() {
        for case in [
            "null",
            "[1,2.5,-0.0,1e16,1e-7,18446744073709551615,-9223372036854775808]",
            r#"{"b":{"é":"\u0001","a":[true,false]},"":"/"}"#,
            r#"[[[[]]],{},"",""]"#,
        ] {
            let serde: serde_json::Value = serde_json::from_str(case).unwrap();
            assert_eq!(
                canonical_of(&json(case)).unwrap(),
                recipe::canonical_json(&serde),
                "{case}"
            );
            assert_eq!(
                hash_of_value(recipe::VALUE, &json(case)).unwrap(),
                recipe::hash_value(recipe::VALUE, &serde)
            );
        }
    }

    #[test]
    fn equality_is_canonical() {
        assert_ne!(json("1"), json("1.0"));
        assert_ne!(json("true"), json("1"));
        assert_ne!(json("0.0"), json("-0.0"));
        assert_eq!(
            json(r#"{"a":[1,{"b":null}]}"#),
            json(r#"{"a":[1,{"b":null}]}"#)
        );
        assert_eq!(Value::Int(5), Value::int(5).unwrap());
    }

    #[test]
    fn edits_do_what_python_did() {
        let cases = [
            ("1", r#"["increment",2]"#, "3"),
            ("1.5", r#"["increment",1]"#, "2.5"),
            ("{}", r#"["set_item","k",1]"#, r#"{"k":1}"#),
            ("[0,0]", r#"["set_item",1,5]"#, "[0,5]"),
            ("[0,0]", r#"["set_item",-1,5]"#, "[0,5]"),
            ("[1]", r#"["append",2]"#, "[1,2]"),
            ("{}", r#"["set_in",["a","b"],1]"#, r#"{"a":{"b":1}}"#),
            (
                r#"{"a":[1,{"b":2}]}"#,
                r#"["set_in",["a",1,"b"],3]"#,
                r#"{"a":[1,{"b":3}]}"#,
            ),
            ("{}", r#"["set_in",[],[1]]"#, "[1]"),
            (
                r#"{"a":{"b":1,"c":2}}"#,
                r#"["delete_in",["a","b"]]"#,
                r#"{"a":{"c":2}}"#,
            ),
            (r#"{"a":1}"#, r#"["delete_in",["x","y"]]"#, r#"{"a":1}"#),
            ("[1,2,3]", r#"["delete_in",[0]]"#, "[2,3]"),
        ];
        for (state, payload, after) in cases {
            assert_eq!(
                text(&edit(state, payload).unwrap()),
                after,
                "{state} {payload}"
            );
        }
    }

    #[test]
    fn edits_fail_as_python_did() {
        for (state, payload, problem) in [
            ("[0]", r#"["set_item",3,1]"#, Problem::Index),
            ("[0]", r#"["set_item","x",1]"#, Problem::Type),
            ("1", r#"["append",1]"#, Problem::Type),
            ("{}", r#"["explode"]"#, Problem::Value),
            (r#"{"a":1}"#, r#"["set_in",["a","b"],1]"#, Problem::Type),
            (
                "9223372036854775807",
                r#"["increment",18446744073709551615]"#,
                Problem::Overflow,
            ),
            ("{}", r#"["set_item",1,1]"#, Problem::Type),
            ("[1]", r#"["delete_in",[5]]"#, Problem::Index),
            ("true", r#"["increment",1]"#, Problem::Type),
        ] {
            assert_eq!(
                edit(state, payload).unwrap_err().problem,
                problem,
                "{state} {payload}"
            );
        }
    }

    #[test]
    fn sets_hold_scalars_and_have_no_json() {
        let set = apply_edit(Value::Set(OrdSet::new()), &Edit::Add(Value::Int(1))).unwrap();
        let set = apply_edit(set, &Edit::Add(Value::Int(1))).unwrap();
        assert_eq!(set.size(), Some(1));
        assert!(apply_edit(set.clone(), &Edit::Add(json("[1]"))).is_err());
        assert!(canonical_of(&set).is_err());
    }

    #[test]
    fn an_edit_leaves_a_clone_alone() {
        let before = json(r#"{"a":{"b":[1,2]},"c":3}"#);
        let after = edit_clone(&before, r#"["set_in",["a","b"],[9]]"#);
        assert_eq!(text(&before), r#"{"a":{"b":[1,2]},"c":3}"#);
        assert_eq!(text(&after), r#"{"a":{"b":[9]},"c":3}"#);
    }

    fn edit_clone(state: &Value, payload: &str) -> Value {
        apply_edit(state.clone(), &edit_of_payload(payload.as_bytes()).unwrap()).unwrap()
    }

    #[test]
    fn a_value_log_converges_and_keeps_old_states() {
        use crate::log::Log;
        let mut alice = Log::new(ValueRules, json("{}"));
        let mut bob = Log::new(ValueRules, json("{}"));
        alice
            .write_change("alice", br#"["set_in",["a"],1]"#)
            .unwrap();
        let kept = alice.state().unwrap().clone();
        bob.write_change("bob", br#"["set_in",["b"],2]"#).unwrap();
        bob.write_change("bob", br#"["set_in",["a"],3]"#).unwrap();
        let from_alice: Vec<Change> = alice.changes().cloned().collect();
        let from_bob: Vec<Change> = bob.changes().cloned().collect();
        alice.merge_changes(from_bob).unwrap();
        bob.merge_changes(from_alice).unwrap();
        assert_eq!(alice.state().unwrap(), bob.state().unwrap());
        assert_eq!(text(alice.state().unwrap()), r#"{"a":3,"b":2}"#);
        assert_eq!(text(&kept), r#"{"a":1}"#);
    }

    #[test]
    fn a_bad_payload_fails_the_read() {
        use crate::log::Log;
        let mut log = Log::new(ValueRules, json("[]"));
        log.write_change("a", b"not json").unwrap();
        assert_eq!(
            log.state().unwrap_err(),
            crate::log::LogError::Rule(EditError::new(
                Problem::Value,
                "not JSON: expected ident at line 1 column 2".to_string()
            ))
        );
    }

    #[test]
    #[ignore = "performance: scripts/test_performance runs it, in release"]
    fn big_maps_edit_and_compare_in_log_time() {
        let mut map = OrdMap::new();
        for i in 0..200_000 {
            map.insert(Arc::from(format!("k{i}").as_str()), Value::Int(i));
        }
        let before = Value::Map(map);
        let started = std::time::Instant::now();
        let mut after = before.clone();
        for i in 0..1000 {
            after = edit_clone(&after, &format!(r#"["set_in",["k{i}"],0]"#));
        }
        assert_ne!(before, after);
        let same = edit_clone(&before, r#"["set_in",["k5"],5]"#);
        assert_eq!(before, same);
        assert!(
            started.elapsed().as_millis() < 500,
            "{:?}",
            started.elapsed()
        );
    }

    fn to_write(state: &str, payload: &str) -> String {
        let edit = serde_json::from_str(payload).unwrap();
        let written = edit_to_write(&json(state), edit);
        String::from_utf8(recipe::canonical_json(&written)).unwrap()
    }

    #[test]
    fn a_negative_index_is_written_as_the_position_it_means_now() {
        let cases = [
            ("[0,0,0]", r#"["set_item",-1,5]"#, r#"["set_item",2,5]"#),
            ("[0,0,0]", r#"["set_item",-3,5]"#, r#"["set_item",0,5]"#),
            ("[0,0]", r#"["delete_in",[-2]]"#, r#"["delete_in",[0]]"#),
            (
                r#"{"a":[[1],[2,3]]}"#,
                r#"["set_in",["a",-1,-2],9]"#,
                r#"["set_in",["a",1,0],9]"#,
            ),
            (
                r#"{"a":[{"b":[1,2]}]}"#,
                r#"["delete_in",["a",-1,"b",-1]]"#,
                r#"["delete_in",["a",0,"b",1]]"#,
            ),
        ];
        for (state, payload, written) in cases {
            assert_eq!(to_write(state, payload), written, "{payload}");
            let replayed = edit(state, written).unwrap();
            assert_eq!(edit(state, payload).unwrap(), replayed, "{payload}");
        }
    }

    #[test]
    fn other_payloads_are_written_as_they_are() {
        let cases = [
            ("[0]", r#"["set_item",-2,5]"#), // out of range: the edit refuses it
            ("[0]", r#"["set_item",0,5]"#),
            ("{}", r#"["set_item","k",5]"#),
            ("{}", r#"["set_in",["a",-1],5]"#), // past what the state holds
            (r#"{"a":1}"#, r#"["set_in",["a",-1],5]"#),
            ("1", r#"["increment",-1]"#),
            ("[]", r#"["append",-1]"#),
            ("[]", r#"["set_in",[],-1]"#),
            ("[[0]]", r#"["set_in",[0,"x"],1]"#),
        ];
        for (state, payload) in cases {
            assert_eq!(to_write(state, payload), payload, "{payload}");
        }
    }

    #[test]
    fn a_malformed_edit_comes_back_as_it_is_for_applying_to_refuse() {
        for payload in [
            r#"["explode",-1]"#,
            r#"["explode"]"#,
            "{}",
            r#"["set_in",-1,2]"#,
            r#"["set_in",1,2]"#,
            r#"["set_item"]"#,
            "-1",
            r#"[-1]"#,
        ] {
            assert_eq!(to_write("[0]", payload), payload);
            assert!(edit("[0]", payload).is_err(), "{payload}");
        }
    }

    #[test]
    fn floats_and_bools_arent_indices() {
        for payload in [r#"["set_item",-1.0,5]"#, r#"["delete_in",[true]]"#] {
            assert_eq!(to_write("[0,0]", payload), payload);
        }
    }

    #[test]
    #[ignore = "performance: scripts/test_performance runs it, in release"]
    fn a_long_path_is_read_once() {
        let depth = 2_000;
        let mut state = Value::List(Vector::new());
        for _ in 0..depth {
            state = Value::List(Vector::unit(state));
        }
        let path = vec![serde_json::json!(-1); depth];
        let started = std::time::Instant::now();
        let written = edit_to_write(&state, serde_json::json!(["delete_in", path]));
        assert!(
            started.elapsed().as_millis() < 200,
            "{:?}",
            started.elapsed()
        );
        assert_eq!(
            written[1]
                .as_array()
                .unwrap()
                .iter()
                .filter(|k| *k == 0)
                .count(),
            depth
        );
    }
}
