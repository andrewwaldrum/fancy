#! /usr/bin/python3

# Test script for json_to_ff.py
import json
import sys
import os

from fancy.json_to_ff import (
    FF_COMPLEXITY,
    FF_DATABANK,
    FF_META,
    FF_STRUCTURE,
    json_to_ff,
    FancyFile,
)


def test_json_to_ff():
    sample_json = {
        "data": "Some data",
        "more_data": "Additional data",
        "structured_complex_data": ["complex_item", "extra_complex_item", "last_item"],
    }
    ff_result = json_to_ff(sample_json)

    assert isinstance(ff_result, FancyFile)
    assert "data" in ff_result.fancy_data
    assert "more_data" in ff_result.fancy_data
    assert "structured_complex_data" in ff_result.fancy_data
    # Add more assertions based on the expected structure of ff_result
    assert FF_META in ff_result.metadata
    assert FF_COMPLEXITY in ff_result.metadata
    assert FF_DATABANK in ff_result.to_dict()[FF_META]
    assert isinstance(ff_result.to_dict()[FF_META][FF_DATABANK], dict)
    assert ff_result.to_dict()[FF_META][FF_COMPLEXITY] >= 0
    # Check that all string values are converted to references in the databank
    for key in ["data", "more_data"]:
        assert ff_result.fancy_data[key].startswith("$ref:")
        ref_value = ff_result.fancy_data[key][5:]
        assert ref_value in ff_result.to_dict()[FF_META][FF_DATABANK]
    for item in ff_result.fancy_data["structured_complex_data"]:
        if isinstance(item, dict):
            for key, value in item.items():
                if isinstance(value, str):
                    assert value in ff_result.to_dict()[FF_META][FF_DATABANK]

    print(ff_result)
    # save ff_result to a file for inspection
    with open("ff_result.json", "w") as f:
        res_str = str(ff_result)
        # write res_str to file
        f.write(res_str)

        # json.dump(ff_result.to_dict(), f, indent=4)


if __name__ == "__main__":
    test_json_to_ff()
