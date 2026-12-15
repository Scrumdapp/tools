import unittest

from openapidocgen.errors import SpecError
from openapidocgen.spec import Resolver

from .helpers import tools_for


SCHEMAS = {
    "components": {
        "schemas": {
            "User": {
                "type": "object",
                "required": ["id"],
                "properties": {
                    "id": {"type": "integer", "format": "int64"},
                    "name": {"type": "string", "nullable": True},
                    "address": {"$ref": "#/components/schemas/Address"},
                    "tags": {"type": "array", "items": {"$ref": "#/components/schemas/Tag"}},
                    "password": {"type": "string", "readOnly": True},
                },
            },
            "Address": {
                "type": "object",
                "required": ["city"],
                "properties": {"city": {"type": "string", "maxLength": 64}},
            },
            "Tag": {"type": "object", "properties": {"label": {"type": "string"}}},
            "Node": {
                "type": "object",
                "properties": {
                    "value": {"type": "integer"},
                    "child": {"$ref": "#/components/schemas/Node"},
                },
            },
            "Role": {"type": "string", "enum": ["STUDENT", "COACH"]},
            "Admin": {
                "allOf": [
                    {"$ref": "#/components/schemas/User"},
                    {"type": "object", "required": ["level"],
                     "properties": {"level": {"type": "integer", "format": "int32"}}},
                ]
            },
            "Loop": {"$ref": "#/components/schemas/Loop"},
        }
    }
}


class TypeNameTests(unittest.TestCase):
    def setUp(self):
        self.tools = tools_for(SCHEMAS)

    def test_scalar_formats(self):
        cases = {
            ("integer", "int64"): "Long",
            ("integer", "int32"): "Int",
            ("integer", None): "Int",
            ("number", "double"): "Double",
            ("number", "float"): "Float",
            ("boolean", None): "Boolean",
            ("string", None): "String",
            ("string", "date"): "Date",
            ("string", "date-time"): "DateTime",
            ("string", "uuid"): "UUID",
            ("string", "binary"): "File",
        }
        for (kind, fmt), expected in cases.items():
            schema = {"type": kind, **({"format": fmt} if fmt else {})}
            self.assertEqual(self.tools.type_name(schema), expected, schema)

    def test_nullable_openapi_30_and_31(self):
        self.assertEqual(self.tools.type_name({"type": "string", "nullable": True}), "String?")
        self.assertEqual(self.tools.type_name({"type": ["integer", "null"], "format": "int64"}), "Long?")
        self.assertEqual(
            self.tools.type_name({"anyOf": [{"$ref": "#/components/schemas/Tag"}, {"type": "null"}]}),
            "Tag?",
        )
        self.assertEqual(
            self.tools.type_name({"type": "string", "nullable": True}, with_nullable=False), "String"
        )

    def test_refs_arrays_maps(self):
        self.assertEqual(self.tools.type_name({"$ref": "#/components/schemas/User"}), "User")
        self.assertEqual(
            self.tools.type_name({"type": "array", "items": {"$ref": "#/components/schemas/Tag"}}),
            "List<Tag>",
        )
        self.assertEqual(
            self.tools.type_name({"type": "object", "additionalProperties": {"type": "integer"}}),
            "Map<String, Int>",
        )
        self.assertEqual(self.tools.type_name({"type": "object"}), "Object")
        self.assertEqual(self.tools.type_name({"$ref": "#/components/schemas/Role"}), "Role")
        self.assertEqual(self.tools.type_name({"type": "string", "format": "year-month"}), "YearMonth")

    def test_all_of_merges_properties(self):
        norm = self.tools.normalize({"$ref": "#/components/schemas/Admin"})
        self.assertEqual(set(norm.schema["properties"]), {"id", "name", "address", "tags", "password", "level"})
        self.assertEqual(set(norm.schema["required"]), {"id", "level"})
        self.assertEqual(norm.name, "Admin")

    def test_circular_ref_is_reported(self):
        with self.assertRaises(SpecError):
            Resolver(SCHEMAS).deref({"$ref": "#/components/schemas/Loop"})

    def test_unresolvable_and_remote_ref(self):
        resolver = Resolver(SCHEMAS)
        with self.assertRaises(SpecError):
            resolver.deref({"$ref": "#/components/schemas/Missing"})
        with self.assertRaises(SpecError):
            resolver.deref({"$ref": "other.yaml#/Foo"})


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.tools = tools_for(SCHEMAS)

    def test_bounds_pattern_enum(self):
        self.assertEqual(
            self.tools.validation({"type": "string", "minLength": 3, "maxLength": 64, "pattern": "^[a-z]+$"}),
            "min 3, max 64, patroon: `^[a-z]+$`",
        )
        self.assertEqual(self.tools.validation({"type": "integer", "minimum": 0, "maximum": 10}), "min 0, max 10")
        self.assertEqual(
            self.tools.validation({"$ref": "#/components/schemas/Role"}), "een van: `STUDENT`, `COACH`"
        )
        self.assertEqual(self.tools.validation({"type": "string", "format": "email"}), "geldig email")

    def test_size_max_only_has_no_min_zero(self):
        self.assertEqual(self.tools.validation({"type": "string", "minLength": 0, "maxLength": 32}), "max 32")

    def test_hint(self):
        self.assertEqual(self.tools.hint({"type": "string", "format": "date"}), "Format: YYYY-MM-DD")
        self.assertEqual(
            self.tools.hint({"type": "integer", "default": 5, "minimum": 1, "maximum": 20}),
            "Standaard: `5`, Tussen 1 en 20",
        )


class ExampleTests(unittest.TestCase):
    def setUp(self):
        self.tools = tools_for(SCHEMAS)

    def test_object_example(self):
        self.assertEqual(
            self.tools.example({"$ref": "#/components/schemas/User"}),
            {
                "id": 1,
                "name": "string",
                "address": {"city": "string"},
                "tags": [{"label": "string"}],
                "password": "string",
            },
        )

    def test_explicit_values_win(self):
        self.assertEqual(self.tools.example({"type": "integer", "example": 42}), 42)
        self.assertEqual(self.tools.example({"type": "integer", "default": 7}), 7)
        self.assertEqual(self.tools.example({"$ref": "#/components/schemas/Role"}), "STUDENT")
        self.assertEqual(self.tools.example({"type": "integer", "minimum": 5}), 5)
        self.assertEqual(self.tools.example({"type": "string", "format": "date"}), "2026-01-01")

    def test_recursive_schema_terminates(self):
        self.assertEqual(
            self.tools.example({"$ref": "#/components/schemas/Node"}),
            {"value": 1, "child": {}},
        )


class FieldTests(unittest.TestCase):
    def setUp(self):
        self.tools = tools_for(SCHEMAS)

    def test_flattens_nested_objects_and_arrays(self):
        rows = self.tools.fields({"$ref": "#/components/schemas/User"})
        self.assertEqual(
            [(r.name, r.type, r.required) for r in rows],
            [
                ("id", "Long", True),
                ("name", "String?", False),
                ("address", "Address", False),
                ("address.city", "String", True),
                ("tags", "List<Tag>", False),
                ("tags[].label", "String", False),
            ],
        )
        self.assertEqual(rows[3].validation, "max 64")

    def test_top_level_array_body(self):
        rows = self.tools.fields({"type": "array", "items": {"$ref": "#/components/schemas/Tag"}})
        self.assertEqual([r.name for r in rows], ["[].label"])

    def test_recursive_fields_terminate(self):
        rows = self.tools.fields({"$ref": "#/components/schemas/Node"})
        self.assertEqual([r.name for r in rows], ["value", "child"])


if __name__ == "__main__":
    unittest.main()
