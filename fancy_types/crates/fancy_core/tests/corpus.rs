//! Every case in the golden corpus makes exactly what it says.

use fancy_core::corpus;

#[test]
fn corpus_cases_make_what_they_say() {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../../corpus/recipes.jsonl");
    let text = std::fs::read_to_string(path).expect("corpus/recipes.jsonl");
    let cases = corpus::cases_of(&text).unwrap();
    assert!(cases.len() >= 80, "corpus shrank to {}", cases.len());
    let failures: Vec<String> = cases
        .iter()
        .filter_map(|case| corpus::check_case(case).err())
        .collect();
    assert!(failures.is_empty(), "{}", failures.join("\n"));
}

#[test]
fn fill_refuses_to_change_what_a_case_says() {
    let case = r#"{"name":"x","kind":"value","json":"1","canonical":"1.0","digest":"fj1:00"}"#;
    let case = corpus::cases_of(case).unwrap().remove(0);
    assert!(corpus::fill_case(case).is_err());
}
