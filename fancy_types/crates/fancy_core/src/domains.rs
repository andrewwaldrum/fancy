//! Domains: a whole described as named parts and their values. The
//! reasoning is in fancy_types/domains.py; this is the reference for the
//! rules: names, paths, the line format, and configurations.

use std::collections::BTreeMap;
use std::fmt;

use serde_json::{Map, Value};

use crate::recipe::{self, Hash, Kind};

// region: declarations

/// One declared domain. A `value` of null is no value.
#[derive(Clone, Debug, PartialEq)]
pub struct Domain {
    pub name: String,
    pub kind: String,
    pub path: Option<String>,
    pub source: Option<String>,
    pub value: Value,
}

/// What a kind of domain allows.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct KindRule {
    /// It's a place in the whole, and needs a path.
    pub path: bool,
    /// It's assigned a value.
    pub valued: bool,
}

/// The kinds with rules. A kind not in them behaves like `meta`.
pub type KindRules = BTreeMap<String, KindRule>;

/// The kinds the core knows: `external` (a dependency) and `meta`.
pub fn default_rules() -> KindRules {
    let value_only = KindRule {
        path: false,
        valued: true,
    };
    [
        ("external".to_string(), value_only),
        ("meta".to_string(), value_only),
    ]
    .into()
}

const META: KindRule = KindRule {
    path: false,
    valued: true,
};

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DomainError(pub String);

impl fmt::Display for DomainError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for DomainError {}

fn error<T>(message: String) -> Result<T, DomainError> {
    Err(DomainError(message))
}

/// A name or kind: a letter or digit, then letters, digits, `._/-`.
pub fn is_name(text: &str) -> bool {
    let mut chars = text.chars();
    chars
        .next()
        .is_some_and(|first| first.is_ascii_alphanumeric())
        && chars.all(|c| c.is_ascii_alphanumeric() || "._/-".contains(c))
}

/// A normalized relative path ("." for the whole tree): no empty or "."
/// parts.
pub fn check_domain_path(path: &str) -> Result<String, DomainError> {
    let parts: Vec<&str> = path
        .split('/')
        .filter(|part| !part.is_empty() && *part != ".")
        .collect();
    if path.starts_with('/') || parts.contains(&"..") {
        return error(format!("path must be inside the work tree: {path:?}"));
    }
    Ok(if parts.is_empty() {
        ".".to_string()
    } else {
        parts.join("/")
    })
}

/// The domain if it's well formed, with its path normalized.
pub fn check_domain(domain: Domain, rules: &KindRules) -> Result<Domain, DomainError> {
    if !is_name(&domain.name) {
        return error(format!("invalid domain name: {:?}", domain.name));
    }
    if !is_name(&domain.kind) {
        return error(format!("invalid kind: {:?}", domain.kind));
    }
    let known = rules.get(&domain.kind);
    let rule = known.copied().unwrap_or(META);
    let has_path = domain.path.as_deref().is_some_and(|path| !path.is_empty());
    if rule.path && !has_path {
        return error(format!("a {} domain needs a path", domain.kind));
    }
    if !rule.path && has_path && known.is_some() {
        return error(format!("a {} domain has no path", domain.kind));
    }
    if !rule.valued && !domain.value.is_null() {
        return error(format!("a {} domain has no value to set", domain.kind));
    }
    let path = match domain.path {
        Some(path) if !path.is_empty() => Some(check_domain_path(&path)?),
        other => other,
    };
    Ok(Domain { path, ..domain })
}

/// A declaration's fields, as JSON, without the ones it lacks.
pub fn fields_of(domain: &Domain) -> Map<String, Value> {
    let mut fields = Map::new();
    fields.insert("name".into(), domain.name.clone().into());
    fields.insert("kind".into(), domain.kind.clone().into());
    for (key, text) in [("path", &domain.path), ("source", &domain.source)] {
        if let Some(text) = text {
            fields.insert(key.into(), text.clone().into());
        }
    }
    if !domain.value.is_null() {
        fields.insert("value".into(), domain.value.clone());
    }
    fields
}

/// A declaration as one line: its canonical JSON.
pub fn domain_line(domain: &Domain) -> String {
    let bytes = recipe::canonical_json(&Value::Object(fields_of(domain)));
    String::from_utf8(bytes).expect("canonical JSON is UTF-8")
}

/// A declaration from its JSON fields.
pub fn domain_of(fields: &Value) -> Result<Domain, String> {
    let Value::Object(fields) = fields else {
        return Err("a declaration is a JSON object".to_string());
    };
    if let Some(unknown) = fields
        .keys()
        .find(|key| !["name", "kind", "path", "source", "value"].contains(&key.as_str()))
    {
        return Err(format!("unknown field {unknown:?}"));
    }
    let text = |key: &str, needed: bool| -> Result<Option<String>, String> {
        match fields.get(key) {
            None | Some(Value::Null) if needed => Err(format!("missing field {key:?}")),
            None | Some(Value::Null) => Ok(None),
            Some(Value::String(text)) => Ok(Some(text.clone())),
            Some(_) => Err(format!("field {key:?} must be a string")),
        }
    };
    Ok(Domain {
        name: text("name", true)?.expect("needed"),
        kind: text("kind", true)?.expect("needed"),
        path: text("path", false)?,
        source: text("source", false)?,
        value: fields.get("value").cloned().unwrap_or(Value::Null),
    })
}

/// Reads declarations, one JSON object per line (split on "\n"; a
/// trailing "\r" is dropped). Blank lines are skipped. `origin` names
/// where they came from, in errors.
pub fn parse_domains(
    text: &str,
    origin: &str,
    rules: &KindRules,
) -> Result<Vec<Domain>, DomainError> {
    let mut found = Vec::new();
    for (number, line) in (1..).zip(text.lines()) {
        if line.trim().is_empty() {
            continue;
        }
        let read = serde_json::from_str::<Value>(line)
            .map_err(|error| error.to_string())
            .and_then(|fields| domain_of(&fields))
            .and_then(|domain| check_domain(domain, rules).map_err(|error| error.0));
        match read {
            Ok(domain) => found.push(domain),
            Err(message) => return error(format!("{origin} line {number}: {message}")),
        }
    }
    Ok(found)
}

/// Writes declarations, sorted, one per line.
pub fn dump_domains(domains: &[Domain]) -> String {
    let mut lines: Vec<String> = domains.iter().map(domain_line).collect();
    lines.sort();
    lines.into_iter().map(|line| line + "\n").collect()
}

/// Declarations by name, each name's distinct ones in the order first
/// seen. More than one means concurrent edits merged.
pub fn group_by_name(domains: &[Domain]) -> BTreeMap<&str, Vec<&Domain>> {
    let mut grouped: BTreeMap<&str, Vec<&Domain>> = BTreeMap::new();
    for domain in domains {
        let same = grouped.entry(&domain.name).or_default();
        if !same.contains(&domain) {
            same.push(domain);
        }
    }
    grouped
}

// endregion

// region: configurations

/// A domain and its value in one configuration; `candidates` holds every
/// value declared, when more than one was (a conflict).
#[derive(Clone, Debug, PartialEq)]
pub struct Equation {
    pub domain: String,
    pub kind: String,
    pub value: Value,
    pub candidates: Vec<Value>,
}

impl Equation {
    pub fn is_conflict(&self) -> bool {
        self.candidates.len() > 1
    }
}

/// The equations the declarations give, by domain name. `value_of` gives
/// a domain's value: the declared one, or one computed (the vcs hashes a
/// folder's files).
pub fn configure<E>(
    domains: &[Domain],
    value_of: &mut dyn FnMut(&Domain) -> Result<Value, E>,
) -> Result<Vec<Equation>, E> {
    let mut equations = Vec::new();
    for (name, declared) in group_by_name(domains) {
        let mut values: Vec<Value> = Vec::new();
        for domain in &declared {
            let value = value_of(domain)?;
            if !values.contains(&value) {
                values.push(value);
            }
        }
        let candidates = if values.len() > 1 {
            values.clone()
        } else {
            Vec::new()
        };
        let value = values.swap_remove(0);
        equations.push(Equation {
            domain: name.to_string(),
            kind: declared[0].kind.clone(),
            value,
            candidates,
        });
    }
    Ok(equations)
}

/// A domain's value as declared.
pub fn declared_value(domain: &Domain) -> Result<Value, std::convert::Infallible> {
    Ok(domain.value.clone())
}

/// The configuration as {domain: value}; a conflict as its candidates.
pub fn as_dict(configuration: &[Equation]) -> Map<String, Value> {
    configuration
        .iter()
        .map(|e| {
            let value = if e.is_conflict() {
                Value::Array(e.candidates.clone())
            } else {
                e.value.clone()
            };
            (e.domain.clone(), value)
        })
        .collect()
}

/// The configuration's content id: equal equations, equal ids.
pub fn configuration_id(configuration: &[Equation]) -> Hash {
    let body = recipe::canonical_json(&Value::Object(as_dict(configuration)));
    recipe::hash_bytes(Kind::new("configuration").expect("a kind"), &body)
}

/// A value typed on a command line: JSON objects, lists, strings, true,
/// false and null are read as JSON; anything else, numbers included
/// (versions like 1.2 aren't numbers), is a string.
pub fn parse_declared_value(text: &str) -> Value {
    let json_like = text.starts_with(['{', '[', '"']) || ["true", "false", "null"].contains(&text);
    json_like
        .then(|| serde_json::from_str(text).ok())
        .flatten()
        .unwrap_or_else(|| Value::String(text.to_string()))
}

// endregion

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn domain(name: &str, kind: &str, path: Option<&str>, value: Value) -> Domain {
        Domain {
            name: name.into(),
            kind: kind.into(),
            path: path.map(Into::into),
            source: None,
            value,
        }
    }

    fn rules() -> KindRules {
        let mut rules = default_rules();
        rules.insert(
            "folder".into(),
            KindRule {
                path: true,
                valued: false,
            },
        );
        rules
    }

    #[test]
    fn names() {
        for good in ["a", "A1", "numpy", "a.b/c-d_e", "0"] {
            assert!(is_name(good), "{good}");
        }
        for bad in ["", "-a", ".a", "a b", "a\n", "é", "/a"] {
            assert!(!is_name(bad), "{bad:?}");
        }
    }

    #[test]
    fn paths() {
        for (path, normal) in [
            ("a", "a"),
            ("./a//b/", "a/b"),
            ("", "."),
            (".", "."),
            ("a/./b", "a/b"),
        ] {
            assert_eq!(check_domain_path(path).unwrap(), normal, "{path}");
        }
        for bad in ["/a", "..", "a/../b", "//a"] {
            assert!(check_domain_path(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn checks() {
        let rules = rules();
        assert!(check_domain(domain("src", "folder", None, Value::Null), &rules).is_err());
        assert_eq!(
            check_domain(domain("src", "folder", Some("./src/"), Value::Null), &rules)
                .unwrap()
                .path
                .as_deref(),
            Some("src")
        );
        assert!(check_domain(domain("src", "folder", Some("src"), json!(1)), &rules).is_err());
        assert!(check_domain(domain("np", "external", Some("x"), json!("1")), &rules).is_err());
        assert!(check_domain(domain("plug", "plugin-kind", Some("x"), json!("1")), &rules).is_ok());
        assert!(check_domain(domain("bad name", "meta", None, Value::Null), &rules).is_err());
        assert!(check_domain(domain("a", "", None, Value::Null), &rules).is_err());
    }

    #[test]
    fn lines_round_trip() {
        let rules = rules();
        let domains = vec![
            domain("numpy", "external", None, json!("1.26.4")),
            domain("src", "folder", Some("src"), Value::Null),
            Domain {
                source: Some("pypi".into()),
                ..domain("docs", "meta", None, json!({"v": [1, 2]}))
            },
        ];
        let text = dump_domains(&domains);
        assert_eq!(
            text.lines().next().unwrap(),
            r#"{"kind":"external","name":"numpy","value":"1.26.4"}"#
        );
        let mut sorted = domains.clone();
        sorted.sort_by_key(domain_line);
        assert_eq!(parse_domains(&text, "domains", &rules).unwrap(), sorted);
        assert_eq!(parse_domains("\n  \r\n", "d", &rules).unwrap(), vec![]);
    }

    #[test]
    fn parse_errors_name_the_line() {
        let rules = rules();
        for (text, message) in [
            ("{\"name\":\"a\",\"kind\":\"meta\"}\nnot json", "f line 2: "),
            (r#"{"name":"a"}"#, "f line 1: missing field \"kind\""),
            (
                r#"{"name":"a","kind":"meta","colour":1}"#,
                "f line 1: unknown field \"colour\"",
            ),
            (
                r#"{"name":1,"kind":"meta"}"#,
                "f line 1: field \"name\" must be a string",
            ),
            ("[1]", "f line 1: a declaration is a JSON object"),
            (
                r#"{"name":"src","kind":"folder"}"#,
                "f line 1: a folder domain needs a path",
            ),
        ] {
            let found = parse_domains(text, "f", &rules).unwrap_err().0;
            assert!(found.starts_with(message), "{found}");
        }
    }

    #[test]
    fn configurations() {
        let declared = vec![
            domain("b", "meta", None, json!(2)),
            domain("a", "meta", None, json!(1)),
            domain("b", "meta", None, json!(3)),
            domain("b", "meta", None, json!(2)),
        ];
        let configuration = configure(&declared, &mut declared_value).unwrap();
        assert_eq!(
            configuration[0],
            Equation {
                domain: "a".into(),
                kind: "meta".into(),
                value: json!(1),
                candidates: vec![]
            }
        );
        assert!(configuration[1].is_conflict());
        assert_eq!(configuration[1].candidates, vec![json!(2), json!(3)]);
        assert_eq!(
            Value::Object(as_dict(&configuration)),
            json!({"a": 1, "b": [2, 3]})
        );
        let swapped = [
            declared[2].clone(),
            declared[0].clone(),
            declared[1].clone(),
        ];
        let again = configure(&swapped, &mut declared_value).unwrap();
        assert_ne!(configuration_id(&configuration), configuration_id(&again));
        assert_eq!(
            configuration_id(&configuration),
            configuration_id(&configure(&declared, &mut declared_value).unwrap())
        );
        let mut computed = |d: &Domain| Ok::<_, String>(json!(d.name.len()));
        assert_eq!(
            configure(&declared, &mut computed).unwrap()[1].value,
            json!(1)
        );
        assert!(configure(&[], &mut declared_value).unwrap().is_empty());
    }

    #[test]
    fn typed_values() {
        assert_eq!(parse_declared_value("1.2"), json!("1.2"));
        assert_eq!(parse_declared_value("true"), json!(true));
        assert_eq!(parse_declared_value("[1, 2]"), json!([1, 2]));
        assert_eq!(parse_declared_value("{bad"), json!("{bad"));
        assert_eq!(parse_declared_value(""), json!(""));
        assert_eq!(parse_declared_value("\"x\""), json!("x"));
    }
}
