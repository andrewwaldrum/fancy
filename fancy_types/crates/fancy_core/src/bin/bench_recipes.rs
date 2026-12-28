//! bench_recipes - times canonical JSON and hashing in Rust alone.
//!
//! Usage: bench_recipes
//! The state has the same shape as bench/bench_fancy.py's, so the numbers
//! line up with the Python ones, less the cost of crossing from Python.

use std::hint::black_box;
use std::time::Instant;

use fancy_core::recipe::{self, Kind};
use serde_json::{Value, json};

fn state_of(nodes: usize) -> Value {
    let bots: Vec<Value> = (0..(nodes / 10).max(1))
        .map(|i| json!({"id": format!("b{i}"), "at": [i as f64 * 0.5, -(i as i64), i % 7], "carry": {"ore": i % 5}, "ok": true}))
        .collect();
    json!({"tick": 1000, "bots": bots})
}

fn millis_of<T>(run: impl Fn() -> T) -> f64 {
    black_box(run()); // warm
    let rounds = 5;
    let start = Instant::now();
    for _ in 0..rounds {
        black_box(run());
    }
    start.elapsed().as_secs_f64() * 1e3 / rounds as f64
}

fn main() {
    let kind = Kind::new("state").expect("kind");
    println!("| n nodes | canonical JSON | + hash | hash bytes only | changes hashed (n) |");
    println!("|---|---|---|---|---|");
    for nodes in [100, 1_000, 10_000, 100_000, 1_000_000] {
        let state = state_of(nodes);
        let body = recipe::canonical_json(&state);
        let encode = millis_of(|| black_box(recipe::canonical_json(&state)));
        let both = millis_of(|| black_box(recipe::hash_value(kind, &state)));
        let bytes = millis_of(|| black_box(recipe::hash_bytes(kind, &body)));
        let changes = millis_of(|| {
            for clock in 0..nodes as u64 {
                black_box(recipe::hash_change(clock, "alice", &[], b"1"));
            }
        });
        println!("| {nodes} | {encode:.3} ms | {both:.3} ms | {bytes:.3} ms | {changes:.3} ms |");
    }
}
