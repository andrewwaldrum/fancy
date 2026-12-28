//! fill_corpus - writes what new corpus cases make into the corpus file.
//!
//! Usage: fill_corpus <corpus.jsonl>...
//! Cases that already say what they make are checked, never changed.

use std::process::ExitCode;

use fancy_core::corpus;
use serde_json::Value;

fn fill_corpus_file(path: &str) -> Result<usize, String> {
    let text = std::fs::read_to_string(path).map_err(|error| format!("{path}: {error}"))?;
    let cases = corpus::cases_of(&text).map_err(|error| format!("{path}: {error}"))?;
    let mut lines = String::new();
    let mut added = 0;
    for case in cases {
        let before = case.len();
        let case = corpus::fill_case(case).map_err(|error| format!("{path}: {error}"))?;
        added += usize::from(case.len() != before);
        lines.push_str(&serde_json::to_string(&Value::Object(case)).expect("JSON"));
        lines.push('\n');
    }
    std::fs::write(path, lines).map_err(|error| format!("{path}: {error}"))?;
    Ok(added)
}

fn main() -> ExitCode {
    let paths: Vec<String> = std::env::args().skip(1).collect();
    if paths.is_empty() {
        eprintln!("fill_corpus: no corpus file given");
        return ExitCode::FAILURE;
    }
    for path in &paths {
        match fill_corpus_file(path) {
            Ok(added) => println!("filled: {path} ({added} new)"),
            Err(error) => {
                eprintln!("fill_corpus: {error}");
                return ExitCode::FAILURE;
            }
        }
    }
    ExitCode::SUCCESS
}
