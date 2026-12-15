from __future__ import annotations

import unittest

from springclientgen.errors import SpecError
from springclientgen.loader import Spec, parse_document

from .helpers import TempDirTestCase


class ParseTests(unittest.TestCase):
    def test_yaml_keys_become_strings(self):
        data = parse_document("responses:\n  200:\n    description: ok\n  true: x\n", "t")
        self.assertEqual(set(data["responses"]), {"200", "true"})

    def test_yaml_dates_stay_strings(self):
        data = parse_document("example: 2024-01-01\n", "t")
        self.assertEqual(data["example"], "2024-01-01")

    def test_json(self):
        self.assertEqual(parse_document('{"a": 1}', "t"), {"a": 1})

    def test_yaml_aliases_keep_identity(self):
        data = parse_document("a: &x {type: string}\nb: *x\n", "t")
        self.assertIs(data["a"], data["b"])

    def test_invalid_yaml(self):
        with self.assertRaisesRegex(SpecError, "invalid YAML"):
            parse_document("a: [", "broken.yaml")


class SpecTests(TempDirTestCase):
    def test_rejects_swagger_2(self):
        path = self.write("s.json", {"swagger": "2.0"})
        with self.assertRaisesRegex(SpecError, "Swagger/OpenAPI 2.0"):
            Spec(path)

    def test_rejects_unknown_version(self):
        path = self.write("s.json", {"openapi": "4.0.0"})
        with self.assertRaisesRegex(SpecError, "unsupported"):
            Spec(path)

    def test_missing_file(self):
        with self.assertRaisesRegex(SpecError, "cannot read"):
            Spec(self.tmp / "nope.yaml")

    def test_external_and_escaped_refs(self):
        path = self.write("api.json", {"openapi": "3.1.0", "paths": {}})
        self.write("defs/common.yaml", "Things:\n  a/b:\n    type: string\n")
        spec = Spec(path)
        key = spec.ref_key("defs/common.yaml#/Things/a~1b", spec.root_file)
        self.assertEqual(spec.lookup(key), {"type": "string"})

    def test_unresolvable_ref(self):
        spec = Spec(self.write("api.json", {"openapi": "3.0.0"}))
        with self.assertRaisesRegex(SpecError, "unresolvable"):
            spec.lookup(spec.ref_key("#/components/schemas/Nope", spec.root_file))

    def test_remote_refs_are_rejected(self):
        spec = Spec(self.write("api.json", {"openapi": "3.0.0"}))
        with self.assertRaisesRegex(SpecError, "remote"):
            spec.ref_key("https://example.com/x.yaml#/A", spec.root_file)

    def test_circular_deref(self):
        document = {
            "openapi": "3.0.0",
            "components": {"parameters": {"A": {"$ref": "#/components/parameters/B"},
                                          "B": {"$ref": "#/components/parameters/A"}}},
        }
        spec = Spec(self.write("api.json", document))
        with self.assertRaisesRegex(SpecError, "circular"):
            spec.deref({"$ref": "#/components/parameters/A"}, spec.root_file)


if __name__ == "__main__":
    unittest.main()
