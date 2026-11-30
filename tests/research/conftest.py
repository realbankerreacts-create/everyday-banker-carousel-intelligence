"""Local image and authorized-manifest fixtures."""

import json

import pytest
from PIL import Image


@pytest.fixture
def manifest(tmp_path):
    path = tmp_path / "manifest.json"
    Image.new("RGB", (4, 4), "red").save(tmp_path / "1.png")
    Image.new("RGB", (4, 4), "green").save(tmp_path / "2.png")

    def write(rows, provenance="test_fixture"):
        path.write_text(json.dumps({"schema_version": 1, "provenance": provenance, "posts": rows}))
        return path

    return write
