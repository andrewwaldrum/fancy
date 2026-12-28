//! The golden corpus: cases that pin what each recipe makes, byte for byte.
//!
//! One JSON object per line, an input and what it must make:
//!
//! ```text
//! {"name": …, "kind": …, "json": <JSON text>,  "canonical": <text>, "digest": …}
//! {"name": …, "kind": …, "hex": <bytes>,       "body_hex": …,       "digest": …}
//! {"name": …, "change": {"clock", "replica", "covers", "payload_hex"}, "body_hex": …, "digest": …}
//! {"name": …, …input…, "refused": true}
//! ```
//!
//! `fill_case` writes in what a new case makes, and refuses to change what
//! an old one says: a recipe that would make something else is a new
//! recipe.

use serde_json::{Map, Value};

use crate::recipe::{self, Digest, Kind};

// region: outcomes

/// What a case's input makes.
#[derive(Debug, PartialEq, Eq)]
pub enum Outcome {
    Made { body: Vec<u8>, digest: Digest },
    Refused(String),
}

/// Runs a case's input through its recipe.
pub fn outcome_of(case: &Map<String, Value>) -> Result<Outcome, String> {
    let kind_of = || -> Result<Kind<'_>, String> {
        let name = text_field(case, "kind")?;
        Kind::new(name).map_err(|error| error.to_string())
    };
    if let Some(text) = case.get("json") {
        let text = text.as_str().ok_or("json must be text")?;
        let kind = kind_of()?;
        return Ok(match recipe::value_of_json(text) {
            Ok(value) => {
                let body = recipe::canonical_json(&value);
                let digest = recipe::digest_of(recipe::Recipe::Fj1, kind, &body);
                Outcome::Made { body, digest }
            }
            Err(error) => Outcome::Refused(error.to_string()),
        });
    }
    if let Some(hex) = case.get("hex") {
        let body = bytes_of_hex(hex.as_str().ok_or("hex must be text")?)?;
        let digest = recipe::hash_bytes(kind_of()?, &body);
        return Ok(Outcome::Made { body, digest });
    }
    if let Some(change) = case.get("change") {
        let change = change.as_object().ok_or("change must be an object")?;
        let clock = change
            .get("clock")
            .and_then(Value::as_u64)
            .ok_or("clock must be a u64")?;
        let replica = text_field(change, "replica")?;
        let payload = bytes_of_hex(text_field(change, "payload_hex")?)?;
        let covers = change
            .get("covers")
            .and_then(Value::as_array)
            .ok_or("covers must be a list")?;
        let mut digests = Vec::with_capacity(covers.len());
        for cover in covers {
            match cover.as_str().map(str::parse::<Digest>) {
                Some(Ok(digest)) => digests.push(digest),
                Some(Err(error)) => return Ok(Outcome::Refused(error.to_string())),
                None => return Err("covers must be text".into()),
            }
        }
        let body = recipe::change_body(clock, replica, &digests, &payload);
        let digest = recipe::digest_of(recipe::Recipe::Fb1, recipe::CHANGE, &body);
        return Ok(Outcome::Made { body, digest });
    }
    Err("a case needs json, hex or change".into())
}

// endregion

// region: checking and filling

/// The fields an outcome writes into its case.
fn expected_of(case: &Map<String, Value>, outcome: &Outcome) -> Map<String, Value> {
    let mut fields = Map::new();
    match outcome {
        Outcome::Made { body, digest } => {
            if case.contains_key("json") {
                let text = String::from_utf8(body.clone()).expect("canonical JSON is UTF-8");
                fields.insert("canonical".into(), text.into());
            } else {
                fields.insert("body_hex".into(), hex_of(body).into());
            }
            fields.insert("digest".into(), digest.to_string().into());
        }
        Outcome::Refused(_) => {
            fields.insert("refused".into(), true.into());
        }
    }
    fields
}

const EXPECTED: [&str; 4] = ["canonical", "body_hex", "digest", "refused"];

/// Checks a case makes what it says. Errors name the first difference.
pub fn check_case(case: &Map<String, Value>) -> Result<(), String> {
    let name = text_field(case, "name")?;
    let expected = expected_of(case, &outcome_of(case)?);
    for field in EXPECTED {
        if case.get(field) != expected.get(field) {
            return Err(format!(
                "{name}: {field} is {:?}, the recipe makes {:?}",
                case.get(field),
                expected.get(field)
            ));
        }
    }
    Ok(())
}

/// A case with what it makes written in. A case that already says
/// something else is an error, never overwritten.
pub fn fill_case(mut case: Map<String, Value>) -> Result<Map<String, Value>, String> {
    let has_expected = EXPECTED.iter().any(|field| case.contains_key(*field));
    if has_expected {
        check_case(&case)?;
        return Ok(case);
    }
    let expected = expected_of(&case, &outcome_of(&case)?);
    case.extend(expected);
    Ok(case)
}

/// Reads corpus text: one case per line; blank lines skipped.
pub fn cases_of(text: &str) -> Result<Vec<Map<String, Value>>, String> {
    text.lines()
        .enumerate()
        .filter(|(_, line)| !line.trim().is_empty())
        .map(|(at, line)| match serde_json::from_str(line) {
            Ok(Value::Object(case)) => Ok(case),
            Ok(_) => Err(format!("line {}: not an object", at + 1)),
            Err(error) => Err(format!("line {}: {error}", at + 1)),
        })
        .collect()
}

// endregion

// region: hex and fields

fn text_field<'a>(case: &'a Map<String, Value>, field: &str) -> Result<&'a str, String> {
    case.get(field)
        .and_then(Value::as_str)
        .ok_or_else(|| format!("{field} must be text"))
}

pub fn hex_of(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

pub fn bytes_of_hex(text: &str) -> Result<Vec<u8>, String> {
    if !text.len().is_multiple_of(2) {
        return Err(format!("odd hex length: {text:?}"));
    }
    (0..text.len())
        .step_by(2)
        .map(|at| {
            u8::from_str_radix(&text[at..at + 2], 16).map_err(|_| format!("bad hex: {text:?}"))
        })
        .collect()
}

// endregion
