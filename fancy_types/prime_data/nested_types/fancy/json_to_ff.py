#! /usr/bin/python3

"""
Convert JSON data to fancy format (ff) data structure.
fancy format (ff) uses references for all values in the JSON data.  Those refereneces can contanin further references.

"""

from dataclasses import dataclass
from importlib.metadata import metadata

FF_META = "__metadata__"
FF_COMPLEXITY = "complexity"
FF_DATABANK = "ref_store"
FF_STRUCTURE = "structured_data"


@dataclass
class FancyFile:
    # start of all data.
    # references stored in metadata[FF_DATABANK]
    # If FancyFile were a dict it would just be structured_data.
    structured_data: dict
    # Metadata and structured data for the fancy file.
    metadata: dict

    def __init__(self):
        self.metadata = {}
        self.metadata[FF_DATABANK] = {}
        self.metadata[FF_COMPLEXITY] = 0
        self.metadata["__fancy_file__"] = "v0"

        self.structured_data = []

    def __add__(self, other):
        if not isinstance(other, FancyFile):
            return NotImplemented
        new_ff = FancyFile()
        new_ff.metadata[FF_DATABANK].update(self.metadata[FF_DATABANK])
        new_ff.metadata[FF_DATABANK].update(other.metadata[FF_DATABANK])
        new_ff.structured_data.update(self.structured_data)
        new_ff.structured_data.update(other.structured_data)
        new_ff.update_complexity()
        return new_ff

    def __sub__(self, other):
        # Diff of two FancyFile instances
        if not isinstance(other, FancyFile):
            return NotImplemented
        new_ff = FancyFile()

        new_ref_list = list(new_ff._get_references())
        new_ff.structured_data = self._get_ref(new_ref_list)
        new_ff.update_complexity()
        return new_ff

    def _get_references(self) -> set:
        references = set()

        def visit(value):
            references = set()
            if isinstance(value, str) and value.startswith("$ref:"):
                references.add(value[5:])
            elif isinstance(value, dict):
                for v in value.values():
                    references.update(visit(v))
            elif isinstance(value, (list, tuple)):
                for v in value:
                    references.update(visit(v))
            return references

        references = visit(self.structured_data)
        return references

    def databank(self) -> dict:
        return self.metadata[FF_DATABANK]

    def _get_ref(self, reference: list[str]) -> dict:
        ref_dict = {}
        databank = self.databank()
        if isinstance(reference, str):
            reference = reference.split(".")
        for key in reference:
            ref_dict[key] = databank.get(key, {})

        return ref_dict

    def __repr__(self):
        return f"FancyFile(metadata={self.metadata}, structured_data={self.structured_data})"

    def to_dict(self) -> dict:
        return {FF_META: self.metadata, FF_STRUCTURE: self.structured_data}

    def from_dict(self, data: dict):
        self.add_dict(data)
        return self

    def get_data(self, key=None, fancy_file=None):
        if fancy_file is None:
            fancy_file = self
        if key is None:
            return (
                fancy_file.structured_data
                if not isinstance(fancy_file, dict)
                else fancy_file.get(FF_STRUCTURE, {})
            )
        if isinstance(fancy_file, dict):
            return fancy_file.get(FF_STRUCTURE, {}).get(key)
        return fancy_file.structured_data.get(key)

    def get_metadata(self, key, fancy_file=None):
        # Retrieve metadata for the given key from the structured_data or self if not provided.
        if fancy_file is None:
            fancy_file = self
        if isinstance(fancy_file, dict):
            return fancy_file.get(FF_META, {}).get(key)
        return fancy_file.metadata.get(key)

    def get_complexity(self, fancy_data=None):
        if fancy_data is None:
            return self.get_metadata(FF_COMPLEXITY)
        if isinstance(fancy_data, FancyFile):
            return fancy_data.get_metadata(FF_COMPLEXITY)
        if isinstance(fancy_data, dict):
            return fancy_data.get(FF_META, {}).get(FF_COMPLEXITY, 0)
        return 0

    def ref_hash(self, value) -> tuple:
        if not isinstance(value, str):
            raise ValueError("Value must be a string")
        ref_hash = hash(value)
        ref_dict = {ref_hash: value}

        return ref_hash, ref_dict

    def calculate_complexity(self, fancy_data=None) -> int:
        if fancy_data is None:
            fancy_data = self
        return self.get_complexity(fancy_data)

    def _calculate_fancy_str(self, key, value) -> tuple:
        if not isinstance(value, str):
            raise ValueError("Value must be a string")
        ref_hash, ref_dict = self.ref_hash(value)
        return f"$ref:{value}", ref_dict

    def _calculate_fancy_dict(self, key, value) -> tuple:
        if not isinstance(value, dict):
            raise ValueError("Value must be a dictionary")
        dict_data = {}
        dict_store = {}
        for k, v in value.items():
            fancy_entry, entry_store = self._calculate_fancy(k, v)
            dict_data[k] = fancy_entry

        ret_entry = {key: dict_data}
        return ret_entry, dict_store

    def _calculate_fancy_list(self, key, value) -> tuple:
        if not isinstance(value, list):
            raise ValueError("Value must be a list")
        list_data = []
        for item in value:
            item_data, item_store = self._calculate_fancy(key, item)
            list_data.append(item_data)
        return list_data, self.databank()

    def make_fancy(self, key, value) -> FancyFile:
        fancy_entry, fancy_store = self._calculate_fancy(key, value)
        self.databank().update(fancy_store)
        return FancyFile(structured_data=fancy_entry, metadata=self.metadata)

    def _calculate_fancy(self, key, value) -> tuple:
        # get a fancy representation of the kvp.
        # return the updated entry and any new ref_store entries
        if isinstance(value, str):
            return self._calculate_fancy_str(key, value)
        if isinstance(value, dict):
            return self._calculate_fancy_dict(key, value)
        if isinstance(value, list):
            return self._calculate_fancy_list(key, value)

        return {key: value}, {}

    def add_str(self, key, value) -> int:
        """Add a string reference to the structured data and databank."""
        if not isinstance(value, str):
            raise ValueError("Value must be a string")

        self.structured_data[key] = f"$ref:{value}"
        self.databank()[value] = value
        self.metadata[FF_COMPLEXITY] += 1
        return 1

    def add_dict(self, data_dict) -> int:
        """Add a dictionary to the structured data and databank."""
        if not isinstance(data_dict, dict):
            raise ValueError("Value must be a dictionary")
        dict_data = {}
        dict_store = {}
        for k, v in data_dict.items():
            fancy_entry, fancy_store = self._calculate_fancy(k, v)
            dict_data[k] = fancy_entry
            dict_store.update(fancy_store)
        self.databank().update(dict_store)
        child_complexity = self.get_complexity(dict_data)
        self.update_complexity()
        self.structured_data.update(dict_data)
        return child_complexity

    def add_list(self, key, value) -> int:
        if not isinstance(value, list):
            raise ValueError("Value must be a list")
        list_data = []
        list_complexity = 0
        for item in value:
            if isinstance(item, (str, dict, list)):
                item_complexity = self.add_to_databank(key, item)
                list_complexity += item_complexity
                item_data = self.structured_data[key]
            else:
                item_data = item
            list_data.append(item_data)
        self.structured_data[key] = list_data
        self.metadata[FF_COMPLEXITY] += list_complexity
        return list_complexity

    def add_to_databank(self, key, value) -> int:
        if isinstance(value, str):
            complexity = self.add_str(key, value)
            return complexity
        if isinstance(value, dict):
            complexity = self.add_dict(key, value)
            return complexity
        if isinstance(value, list):
            complexity = self.add_list(key, value)
            return complexity
        self.structured_data[key] = value
        return 0

    @DeprecationWarning
    def flatten(self) -> dict:
        """Traverses the fancy file and returns a flattened dictionary representation."""
        flattened = {}

        def _flatten(data, parent_key=""):
            if isinstance(data, dict):
                for k, v in data.items():
                    new_key = f"{parent_key}.{k}" if parent_key else k
                    _flatten(v, new_key)
            elif isinstance(data, list):
                for i, item in enumerate(data):
                    new_key = f"{parent_key}[{i}]"
                    _flatten(item, new_key)
            else:
                flattened[parent_key] = data

        _flatten(self.structured_data)
        return flattened


if __name__ == "__main__":
    import json
    import sys

    if len(sys.argv) != 2:
        print("Usage: json_to_ff <json_file>")
        sys.exit(1)
    with open(sys.argv[1], "r") as f:
        json_data = json.load(f)
    ff_data = FancyFile()
    ff_data.from_dict(json_data)
    print(json.dumps(ff_data.to_dict(), indent=4))
