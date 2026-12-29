//! fancy_core: the reference implementation of fancy_types.
//!
//! No Python here; `fancy_py` binds it. See `docs/design.md`.

pub mod change;
pub mod compose;
pub mod corpus;
pub mod dependent;
pub mod domains;
pub mod horizon;
pub mod log;
pub mod loose;
pub mod pack;
pub mod recipe;
pub mod refs;
pub mod required;
pub mod rest;
pub mod store;
pub mod value;
