from conflux import Value

alice = Value(1, replica="alice")
bob = Value(1, replica="bob")

assert alice + 1 == 2
assert alice.hashes() == set()

alice += 1
bob += 1
alice.merge(bob.get_changes(alice.missing_hashes(bob.hashes())))
assert alice.value == 3

settings = Value({"color": "gray"}, replica="alice")
settings["color"] = "red"
assert settings["color"] == "red"

items = Value([], replica="alice")
items.append("pear")
assert list(items) == ["pear"]
print(list(items))
print(alice)
