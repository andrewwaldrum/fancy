//! Recipes: how content is turned into bytes, and the hash taken of them.
//!
//! A hash names its recipe, and the recipe and kind are hashed with the
//! body, so equal content under different recipes or kinds never shares a
//! hash:
//!
//! ```text
//! hash  = BLAKE3( recipe ‖ 0x00 ‖ kind ‖ 0x00 ‖ body )
//! written   <recipe>:<64 lower-case hex digits>
//! ```
//!
//! `docs/recipes.md` is the spec; `corpus/recipes.jsonl` pins it.

use std::fmt;
use std::str::FromStr;

use serde_json::Value;

// region: recipes and kinds

/// An encoding plus a hash function. Each is fixed forever once released:
/// changing what one does means adding a new one.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum Recipe {
    /// The canonical JSON of a value (`canonical_json`), hashed with BLAKE3.
    Fj1,
    /// Bytes as given, hashed with BLAKE3.
    Fb1,
}

impl Recipe {
    pub const ALL: [Recipe; 2] = [Recipe::Fj1, Recipe::Fb1];

    pub fn name(self) -> &'static str {
        match self {
            Recipe::Fj1 => "fj1",
            Recipe::Fb1 => "fb1",
        }
    }
}

impl fmt::Display for Recipe {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.name())
    }
}

impl FromStr for Recipe {
    type Err = RecipeError;

    fn from_str(text: &str) -> Result<Self, Self::Err> {
        Recipe::ALL
            .into_iter()
            .find(|recipe| recipe.name() == text)
            .ok_or_else(|| RecipeError::UnknownRecipe(text.to_string()))
    }
}

/// What a body is (`value`, `blob`, `change`, ...). Hashed with the body,
/// so the same bytes as two kinds give two hashes.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct Kind<'a>(&'a str);

impl<'a> Kind<'a> {
    /// A kind is non-empty, and has no NUL (the separator) in it.
    pub fn new(name: &'a str) -> Result<Self, RecipeError> {
        if name.is_empty() || name.contains('\0') {
            return Err(RecipeError::BadKind(name.to_string()));
        }
        Ok(Kind(name))
    }

    pub fn name(self) -> &'a str {
        self.0
    }
}

pub const VALUE: Kind<'static> = Kind("value");
pub const BLOB: Kind<'static> = Kind("blob");
pub const CHANGE: Kind<'static> = Kind("change");
/// A state a log starts from: its initial state or keyframe.
pub const LOG_STATE: Kind<'static> = Kind("log-state");
/// A log at rest: its clock, base, state, changes and retired hashes.
pub const HEAD: Kind<'static> = Kind("head");

// endregion

// region: errors

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum RecipeError {
    UnknownRecipe(String),
    BadKind(String),
    BadHash(String),
    /// JSON text that isn't one canonical value (bad syntax, NaN, a number
    /// out of range, a lone surrogate, nesting past `MAX_DEPTH`).
    BadJson(String),
}

impl fmt::Display for RecipeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            RecipeError::UnknownRecipe(name) => write!(f, "unknown recipe: {name:?}"),
            RecipeError::BadKind(name) => {
                write!(f, "a kind is non-empty, with no NUL: {name:?}")
            }
            RecipeError::BadHash(text) => write!(f, "not a hash: {text:?}"),
            RecipeError::BadJson(why) => write!(f, "not canonical JSON: {why}"),
        }
    }
}

impl std::error::Error for RecipeError {}

// endregion

// region: hashes

/// A hash and the recipe it was taken under.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub struct Hash {
    pub recipe: Recipe,
    pub bytes: [u8; 32],
}

impl std::hash::Hash for Hash {
    /// A hash's bytes are already uniform: eight of them hash it (see
    /// `IdHasher`). Equal hashes write equal words.
    fn hash<H: std::hash::Hasher>(&self, state: &mut H) {
        let word = u64::from_le_bytes(self.bytes[..8].try_into().expect("8 bytes"));
        state.write_u64(word ^ self.recipe as u64);
    }
}

/// A hasher for hashes: the word a hash writes is its hash. BLAKE3's
/// output is uniform, and two hashes colliding in 64 bits on purpose
/// would take about 2^64 work, so tables keyed by hash stay balanced.
#[derive(Default, Clone, Copy)]
pub struct IdHasher(u64);

impl std::hash::Hasher for IdHasher {
    fn finish(&self) -> u64 {
        self.0
    }

    fn write_u64(&mut self, word: u64) {
        self.0 = self.0.rotate_left(29) ^ word;
    }

    fn write(&mut self, bytes: &[u8]) {
        // Not used by Hash; correct, if slower, for anything else.
        for chunk in bytes.chunks(8) {
            let mut word = [0u8; 8];
            word[..chunk.len()].copy_from_slice(chunk);
            self.write_u64(u64::from_le_bytes(word).wrapping_mul(0x9E37_79B9_7F4A_7C15));
        }
    }
}

pub type BuildIdHasher = std::hash::BuildHasherDefault<IdHasher>;

/// A map keyed by hash, hashed by `IdHasher`.
pub type ByHash<V> = std::collections::HashMap<Hash, V, BuildIdHasher>;

/// A set of hashes, hashed by `IdHasher`.
pub type Hashes = std::collections::HashSet<Hash, BuildIdHasher>;

impl fmt::Display for Hash {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.recipe.name())?;
        f.write_str(":")?;
        for byte in self.bytes {
            write!(f, "{byte:02x}")?;
        }
        Ok(())
    }
}

impl fmt::Debug for Hash {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        fmt::Display::fmt(self, f)
    }
}

impl FromStr for Hash {
    type Err = RecipeError;

    /// Reads `<recipe>:<64 lower-case hex>`, and nothing else.
    fn from_str(text: &str) -> Result<Self, Self::Err> {
        let bad = || RecipeError::BadHash(text.to_string());
        let (name, hex) = text.split_once(':').ok_or_else(bad)?;
        let recipe = name.parse::<Recipe>()?;
        if hex.len() != 64 {
            return Err(bad());
        }
        let mut bytes = [0u8; 32];
        for (slot, pair) in bytes.iter_mut().zip(hex.as_bytes().chunks(2)) {
            *slot =
                (nibble_of(pair[0]).ok_or_else(bad)? << 4) | nibble_of(pair[1]).ok_or_else(bad)?;
        }
        Ok(Hash { recipe, bytes })
    }
}

fn nibble_of(byte: u8) -> Option<u8> {
    match byte {
        b'0'..=b'9' => Some(byte - b'0'),
        b'a'..=b'f' => Some(byte - b'a' + 10),
        _ => None,
    }
}

/// The hash of a body of some kind under a recipe.
pub fn hash_of_body(recipe: Recipe, kind: Kind, body: &[u8]) -> Hash {
    let mut hasher = blake3::Hasher::new();
    hasher.update(recipe.name().as_bytes());
    hasher.update(&[0]);
    hasher.update(kind.name().as_bytes());
    hasher.update(&[0]);
    hasher.update(body);
    Hash {
        recipe,
        bytes: *hasher.finalize().as_bytes(),
    }
}

// endregion

// region: canonical JSON

/// The deepest nesting of lists and maps a canonical value may have: the
/// most `serde_json` reads back.
pub const MAX_DEPTH: usize = 127;

/// The one encoding of a value: `serde_json`'s compact output, maps sorted
/// by key bytes. A `Value` can't hold NaN, infinities, or non-string keys,
/// so every `Value` has one.
pub fn canonical_json(value: &Value) -> Vec<u8> {
    serde_json::to_vec(value).expect("a serde_json::Value always serializes")
}

/// Reads JSON text as a value, refusing what has no canonical form.
pub fn serde_value_of_json(text: &str) -> Result<Value, RecipeError> {
    serde_json::from_str(text).map_err(|error| RecipeError::BadJson(error.to_string()))
}

/// The hash of a value of some kind.
pub fn hash_value(kind: Kind, value: &Value) -> Hash {
    hash_of_body(Recipe::Fj1, kind, &canonical_json(value))
}

/// The hash of bytes of some kind.
pub fn hash_bytes(kind: Kind, bytes: &[u8]) -> Hash {
    hash_of_body(Recipe::Fb1, kind, bytes)
}

// endregion

// region: changes

/// The body a change is hashed by: the canonical JSON of
/// `[clock, replica, covers]`, a newline, then the payload. Canonical JSON
/// holds no raw newline, so the split is unambiguous.
pub fn encode_change_body(clock: u64, replica: &str, covers: &[Hash], payload: &[u8]) -> Vec<u8> {
    let covers: Vec<Value> = covers
        .iter()
        .map(|hash| Value::String(hash.to_string()))
        .collect();
    let header = Value::Array(vec![clock.into(), replica.into(), Value::Array(covers)]);
    let mut body = canonical_json(&header);
    body.push(b'\n');
    body.extend_from_slice(payload);
    body
}

/// The hash that names a change.
pub fn hash_change(clock: u64, replica: &str, covers: &[Hash], payload: &[u8]) -> Hash {
    hash_of_body(
        Recipe::Fb1,
        CHANGE,
        &encode_change_body(clock, replica, covers, payload),
    )
}

// endregion

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn keys_sort_by_bytes_whatever_the_features() {
        // preserve_order turned on by any crate in the build would break this.
        let value = serde_value_of_json(r#"{"b":1,"a":2,"é":3,"Z":4}"#).unwrap();
        assert_eq!(
            canonical_json(&value),
            r#"{"Z":4,"a":2,"b":1,"é":3}"#.as_bytes()
        );
    }

    #[test]
    fn hashes_round_trip_as_text() {
        let hash = hash_value(VALUE, &json!({"a": [1, 2.5, null]}));
        let text = hash.to_string();
        assert!(text.starts_with("fj1:"));
        assert_eq!(text.len(), 4 + 64);
        assert_eq!(text.parse::<Hash>().unwrap(), hash);
    }

    #[test]
    fn hash_text_is_strict() {
        let good = hash_bytes(BLOB, b"x").to_string();
        for bad in [
            "".to_string(),
            "fb1".to_string(),
            "fb1:".to_string(),
            good.to_uppercase(),
            good.replace("fb1:", "sha256:"),
            good[..good.len() - 1].to_string(),
            format!("{good}0"),
            good.replacen(':', "", 1),
        ] {
            assert!(bad.parse::<Hash>().is_err(), "{bad:?} parsed");
        }
    }

    #[test]
    fn recipe_and_kind_separate_equal_bodies() {
        let body = br#"{"a":1}"#;
        let as_value = hash_of_body(Recipe::Fj1, VALUE, body);
        assert_ne!(as_value, hash_of_body(Recipe::Fb1, VALUE, body));
        assert_ne!(as_value, hash_of_body(Recipe::Fj1, BLOB, body));
        assert_eq!(as_value, hash_value(VALUE, &json!({"a": 1})));
    }

    #[test]
    fn kinds_refuse_empty_and_nul() {
        assert!(Kind::new("").is_err());
        assert!(Kind::new("a\0b").is_err());
        assert_eq!(Kind::new("commit").unwrap().name(), "commit");
    }

    #[test]
    fn change_header_has_no_raw_newline() {
        let body = encode_change_body(3, "line\nbreak", &[], b"payload");
        let split = body.iter().position(|&byte| byte == b'\n').unwrap();
        assert_eq!(&body[..split], br#"[3,"line\nbreak",[]]"#);
        assert_eq!(&body[split + 1..], b"payload");
    }

    #[test]
    fn depth_limit_is_what_serde_json_reads() {
        let at = "[".repeat(MAX_DEPTH) + &"]".repeat(MAX_DEPTH);
        let past = "[".repeat(MAX_DEPTH + 1) + &"]".repeat(MAX_DEPTH + 1);
        assert!(serde_value_of_json(&at).is_ok());
        assert!(serde_value_of_json(&past).is_err());
    }
}
