from fancy_types import Value

alice = Value(1, replica="alice")
bob = Value(1, replica="bob")

assert alice + 1 == 2
assert alice.hashes() == set()

alice += 1
bob += 1
alice.merge_changes(bob.get_changes(alice.missing_hashes(bob.hashes())))
assert alice.value == 3

settings = Value({"color": "gray"}, replica="alice")
settings["color"] = "red"
assert settings["color"] == "red"

items = Value([], replica="alice")
items.append("pear")
assert list(items) == ["pear"]
print(list(items))
print(alice)


# Sync modes. Bob edits a draft several times; only his last edit to each
# key matters to the final state.
def edited_draft(name):
    draft = Value({"title": "", "body": ""}, replica=name)
    for title in ("Draft", "Draft 2", "Final"):
        draft["title"] = title
    draft["body"] = "Hello"
    return draft


# "all" (the default) copies every change: both replicas end up holding the
# whole history.
alice = Value({"title": "", "body": ""}, replica="alice")
bob = edited_draft("bob")
alice.sync_changes(bob)
assert alice == bob == {"title": "Final", "body": "Hello"}
assert alice.hashes() == bob.hashes()
print("all:", len(alice.hashes()), "of", len(bob.hashes()), "changes")

# "required" copies only the changes needed to reach the same state. The
# overwritten titles are skipped, so the replicas agree on the value but not
# on the hashes they hold.
alice = Value({"title": "", "body": ""}, replica="alice")
bob = edited_draft("bob")
alice.sync_required_changes(bob)
assert alice == bob == {"title": "Final", "body": "Hello"}
assert alice.hashes() < bob.hashes()
print("required:", len(alice.hashes()), "of", len(bob.hashes()), "changes")

# Edits on both sides: each replica takes what it needs from the other.
alice["body"] = "Hello, world"
bob["title"] = "Final (v2)"
alice.sync_required_changes(bob)
assert alice == bob == {"title": "Final (v2)", "body": "Hello, world"}

# minimal_changes is what "required" would send from scratch: the fewest of
# a replica's changes that replay to its current value.
print("minimal:", len(bob.minimal_changes()), "of", len(bob.hashes()), "changes")
