from __future__ import annotations

import unittest

from springclientgen.model import AliasModel, DataClassModel, EnumModel, SealedModel

from .helpers import TempDirTestCase, ok, ref, spec


class SchemaTests(TempDirTestCase):
    def models(self, schemas: dict, **options):
        return {model.name: model for model in self.api(spec(schemas=schemas), **options).models}

    def prop(self, model: DataClassModel, json_name: str):
        return next(p for p in model.properties if p.json_name == json_name)

    def test_primitive_formats(self):
        files = self.generate(
            spec(
                schemas={
                    "All": {
                        "type": "object",
                        "required": ["a"],
                        "properties": {
                            "a": {"type": "string"},
                            "b": {"type": "string", "format": "date"},
                            "c": {"type": "string", "format": "date-time"},
                            "d": {"type": "string", "format": "uuid"},
                            "e": {"type": "string", "format": "uri"},
                            "f": {"type": "string", "format": "byte"},
                            "g": {"type": "integer"},
                            "h": {"type": "integer", "format": "int64"},
                            "i": {"type": "number"},
                            "j": {"type": "number", "format": "float"},
                            "k": {"type": "number", "format": "double"},
                            "l": {"type": "boolean"},
                            "m": {"type": "array", "items": {"type": "string"}},
                            "n": {"type": "array", "uniqueItems": True, "items": {"type": "integer"}},
                            "o": {"type": "object", "additionalProperties": {"type": "integer"}},
                            "p": {"type": "object"},
                            "q": {},
                            "r": {"type": "string", "format": "duration"},
                        },
                    }
                }
            )
        )
        self.assertLines(
            files["All.kt"],
            "val a: String,",
            "val b: LocalDate? = null,",
            "val c: OffsetDateTime? = null,",
            "val d: UUID? = null,",
            "val e: URI? = null,",
            "val f: ByteArray? = null,",
            "val g: Int? = null,",
            "val h: Long? = null,",
            "val i: BigDecimal? = null,",
            "val j: Float? = null,",
            "val k: Double? = null,",
            "val l: Boolean? = null,",
            "val m: List<String>? = null,",
            "val n: Set<Int>? = null,",
            "val o: Map<String, Int>? = null,",
            "val p: Map<String, Any?>? = null,",
            "val q: Any? = null,",
            "val r: Duration? = null,",
            "import java.time.OffsetDateTime",
        )

    def test_nullable_forms(self):
        models = self.models(
            {
                "N": {
                    "type": "object",
                    "required": ["a", "b", "c", "d"],
                    "properties": {
                        "a": {"type": "string", "nullable": True},
                        "b": {"type": ["string", "null"]},
                        "c": {"oneOf": [ref("Other"), {"type": "null"}]},
                        "d": {"type": "string"},
                    },
                },
                "Other": {"type": "object", "properties": {"x": {"type": "string"}}},
            }
        )
        model = models["N"]
        self.assertTrue(self.prop(model, "a").type.nullable)
        self.assertTrue(self.prop(model, "b").type.nullable)
        self.assertTrue(self.prop(model, "c").type.nullable)
        self.assertEqual(self.prop(model, "c").type.simple, "Other")
        self.assertFalse(self.prop(model, "d").type.nullable)

    def test_required_nullable_has_no_default(self):
        files = self.generate(
            spec(schemas={"N": {"type": "object", "required": ["a"],
                                "properties": {"a": {"type": "string", "nullable": True}}}})
        )
        self.assertLines(files["N.kt"], "val a: String?,")

    def test_json_names_and_keywords(self):
        files = self.generate(
            spec(
                schemas={
                    "K": {
                        "type": "object",
                        "properties": {
                            "pet_id": {"type": "integer"},
                            "class": {"type": "string"},
                            "in": {"type": "string"},
                            "isActive": {"type": "boolean"},
                            "plain": {"type": "string"},
                        },
                    }
                }
            )
        )
        self.assertLines(
            files["K.kt"],
            '@get:JsonProperty("pet_id")',
            '@param:JsonProperty("pet_id")',
            "val petId: Int? = null,",
            '@get:JsonProperty("class")',
            "val clazz: String? = null,",
            "val `in`: String? = null,",
            '@get:JsonProperty("isActive")',
            "val plain: String? = null,",
        )
        self.assertNotIn('JsonProperty("plain")', files["K.kt"])
        self.assertNotIn('JsonProperty("in")', files["K.kt"])

    def test_include_nulls(self):
        document = spec(schemas={"A": {"type": "object", "properties": {"a": {"type": "string"}}}})
        self.assertIn("JsonInclude.Include.NON_NULL", self.generate(document)["A.kt"])
        self.assertNotIn("JsonInclude", self.generate(document, include_nulls=True)["A.kt"])

    def test_inline_objects_and_enums_get_names(self):
        models = self.models(
            {
                "Pet": {
                    "type": "object",
                    "properties": {
                        "status": {"type": "string", "enum": ["a", "b"]},
                        "owner": {"type": "object", "properties": {"name": {"type": "string"}}},
                        "toys": {"type": "array", "items": {"type": "object", "properties": {"n": {"type": "string"}}}},
                        "extra": {"type": "object", "additionalProperties": {"type": "object", "properties": {"v": {"type": "integer"}}}},
                    },
                }
            }
        )
        self.assertIsInstance(models["PetStatus"], EnumModel)
        self.assertIsInstance(models["PetOwner"], DataClassModel)
        self.assertIsInstance(models["PetToysItem"], DataClassModel)
        self.assertIsInstance(models["PetExtraValue"], DataClassModel)

    def test_inline_names_do_not_clash_with_components(self):
        models = self.models(
            {
                "Pet": {"type": "object", "properties": {"status": {"type": "string", "enum": ["a"]}}},
                "PetStatus": {"type": "object", "properties": {"x": {"type": "string"}}},
            }
        )
        self.assertIsInstance(models["PetStatus"], DataClassModel)
        self.assertIsInstance(models["PetStatus2"], EnumModel)

    def test_case_insensitive_model_names(self):
        models = self.models(
            {"Pet": {"type": "string"}, "PET": {"type": "integer"}}
        )
        self.assertEqual(set(models), {"Pet", "PET2"})

    def test_enums(self):
        files = self.generate(
            spec(
                schemas={
                    "S": {"type": "string", "enum": ["in-review", "done", "done", "", "1st"]},
                    "I": {"type": "integer", "format": "int64", "enum": [1, -2]},
                    "N": {"type": "number", "enum": [1.5]},
                    "X": {"type": "string", "enum": ["a", "b"], "x-enum-varnames": ["ALPHA", "BETA"]},
                    "Nullable": {"type": "string", "nullable": True, "enum": ["a", None]},
                }
            )
        )
        self.assertLines(
            files["S.kt"],
            'enum class S(@get:JsonValue val value: String) {',
            'IN_REVIEW("in-review"),',
            'DONE("done"),',
            'EMPTY(""),',
            '_1ST("1st");',
            "override fun toString(): String = value",
            "fun fromValue(value: String): S =",
        )
        self.assertLines(files["I.kt"], "VALUE_1(1L),", "VALUE_MINUS_2(-2L);", "override fun toString(): String = value.toString()")
        self.assertLines(files["N.kt"], "VALUE_1_5(1.5);")
        self.assertLines(files["X.kt"], 'ALPHA("a"),', 'BETA("b");')
        self.assertLines(files["Nullable.kt"], 'A("a");')

    def test_boolean_enum_is_a_plain_boolean(self):
        models = self.models({"B": {"type": "boolean", "enum": [True]}})
        self.assertIsInstance(models["B"], AliasModel)

    def test_aliases(self):
        files = self.generate(
            spec(
                schemas={
                    "Id": {"type": "string", "format": "uuid"},
                    "Ids": {"type": "array", "items": ref("Id")},
                    "Same": ref("Id"),
                    "Free": {"type": "object"},
                    "Loop": {"type": "array", "items": ref("Loop")},
                    "NullableName": {"type": ["string", "null"]},
                    "Holder": {"type": "object", "properties": {"name": ref("NullableName")},
                               "required": ["name"]},
                }
            )
        )
        self.assertLines(files["Id.kt"], "typealias Id = UUID")
        self.assertLines(files["Ids.kt"], "typealias Ids = List<Id>")
        self.assertLines(files["Same.kt"], "typealias Same = Id")
        self.assertLines(files["Free.kt"], "typealias Free = Map<String, Any?>")
        self.assertLines(files["Loop.kt"], "typealias Loop = List<Any>")
        # The alias itself is non-null; references to the nullable component are nullable.
        self.assertLines(files["NullableName.kt"], "typealias NullableName = String")
        self.assertLines(files["Holder.kt"], "val name: NullableName?,")

    def test_all_of_merges_properties(self):
        models = self.models(
            {
                "Base": {"type": "object", "required": ["id"], "properties": {"id": {"type": "integer"}}},
                "Named": {
                    "allOf": [ref("Base"), {"type": "object", "required": ["name"],
                                            "properties": {"name": {"type": "string"}}}],
                    "description": "Merged",
                },
            }
        )
        named = models["Named"]
        self.assertEqual([p.json_name for p in named.properties], ["id", "name"])
        self.assertTrue(all(p.required for p in named.properties))
        self.assertEqual(named.implements, [])

    def test_single_ref_wrappers_are_transparent(self):
        models = self.models(
            {
                "Pet": {"type": "object", "properties": {"a": {"type": "string"}}},
                "Holder": {
                    "type": "object",
                    "properties": {
                        "pet": {"allOf": [ref("Pet")], "description": "with docs"},
                        "maybe": {"anyOf": [ref("Pet"), {"type": "null"}]},
                    },
                },
            }
        )
        holder = models["Holder"]
        self.assertEqual(self.prop(holder, "pet").type.simple, "Pet")
        self.assertEqual(self.prop(holder, "pet").description, "with docs")
        self.assertEqual(self.prop(holder, "maybe").type.simple, "Pet")
        self.assertNotIn("HolderPet", models)

    def test_discriminator_inheritance(self):
        document = spec(
            schemas={
                "Pet": {
                    "type": "object",
                    "required": ["petType", "name"],
                    "discriminator": {"propertyName": "petType", "mapping": {"kitty": "#/components/schemas/Cat"}},
                    "properties": {
                        "petType": {"type": "string"},
                        "name": {"type": "string"},
                        "mood": {"type": "string", "enum": ["happy", "sad"]},
                    },
                },
                "Cat": {"allOf": [ref("Pet"), {"type": "object", "properties": {"indoor": {"type": "boolean"}}}]},
                "Dog": {"allOf": [ref("Pet"), {"type": "object", "properties": {"bark": {"type": "boolean"}}}]},
            }
        )
        files = self.generate(document)
        self.assertLines(
            files["Pet.kt"],
            '@JsonTypeInfo(use = JsonTypeInfo.Id.NAME, include = JsonTypeInfo.As.EXISTING_PROPERTY, property = "petType", visible = true)',
            'JsonSubTypes.Type(value = Cat::class, name = "kitty"),',
            'JsonSubTypes.Type(value = Dog::class, name = "Dog"),',
            "sealed interface Pet {",
            "val petType: String",
            "val mood: PetMood?",
        )
        self.assertLines(
            files["Cat.kt"],
            'override val petType: String = "kitty",',
            "override val name: String,",
            "override val mood: PetMood? = null,",
            "val indoor: Boolean? = null,",
            ") : Pet",
        )
        # The inline enum is shared, not duplicated per subtype.
        self.assertNotIn("CatMood.kt", files)

    def test_one_of_with_discriminator_mapping(self):
        files = self.generate(
            spec(
                schemas={
                    "Shape": {
                        "oneOf": [ref("Circle"), ref("Square")],
                        "discriminator": {"propertyName": "kind", "mapping": {"c": "Circle", "s": "Square"}},
                    },
                    "Circle": {"type": "object", "required": ["kind"], "properties": {"kind": {"type": "string"}, "r": {"type": "number"}}},
                    "Square": {"type": "object", "properties": {"side": {"type": "number"}}},
                }
            )
        )
        # Square lacks the property, so Jackson must add it itself.
        self.assertLines(
            files["Shape.kt"],
            '@JsonTypeInfo(use = JsonTypeInfo.Id.NAME, include = JsonTypeInfo.As.PROPERTY, property = "kind")',
            'JsonSubTypes.Type(value = Circle::class, name = "c"),',
            "sealed interface Shape",
        )
        self.assertLines(files["Circle.kt"], 'val kind: String = "c",', ") : Shape")

    def test_one_of_without_discriminator_uses_deduction(self):
        files = self.generate(
            spec(
                schemas={
                    "Payment": {"oneOf": [ref("Card"), ref("Bank")]},
                    "Card": {"type": "object", "properties": {"number": {"type": "string"}}},
                    "Bank": {"type": "object", "properties": {"iban": {"type": "string"}}},
                }
            )
        )
        self.assertLines(files["Payment.kt"], "@JsonTypeInfo(use = JsonTypeInfo.Id.DEDUCTION)", "JsonSubTypes.Type(value = Card::class),")

    def test_inline_one_of_of_refs(self):
        models = self.models(
            {
                "Holder": {"type": "object", "properties": {"pay": {"oneOf": [ref("Card"), ref("Bank")]}}},
                "Card": {"type": "object", "properties": {"number": {"type": "string"}}},
                "Bank": {"type": "object", "properties": {"iban": {"type": "string"}}},
            }
        )
        self.assertIsInstance(models["HolderPay"], SealedModel)
        self.assertEqual(models["Card"].implements, ["HolderPay"])

    def test_mixed_one_of_falls_back_to_any(self):
        models = self.models(
            {
                "Mixed": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
                "Holder": {"type": "object", "properties": {"v": {"anyOf": [{"type": "string"}, ref("Holder")]}}},
            }
        )
        self.assertEqual(models["Mixed"].target.simple, "Any")
        self.assertEqual(self.prop(models["Holder"], "v").type.simple, "Any")

    def test_recursive_models(self):
        models = self.models(
            {"Node": {"type": "object", "properties": {"children": {"type": "array", "items": ref("Node")},
                                                       "parent": ref("Node")}}}
        )
        node = models["Node"]
        self.assertEqual(self.prop(node, "children").type.args[0].simple, "Node")

    def test_type_and_schema_mappings(self):
        files = self.generate(
            spec(
                schemas={
                    "Money": {"type": "object", "properties": {"amount": {"type": "number"}}},
                    "Order": {
                        "type": "object",
                        "properties": {
                            "total": ref("Money"),
                            "at": {"type": "string", "format": "date-time"},
                            "count": {"type": "number"},
                        },
                    },
                }
            ),
            type_mappings={"string:date-time": "java.time.Instant", "number": "kotlin.Double"},
            schema_mappings={"Money": "com.acme.shared.Money"},
        )
        self.assertNotIn("Money.kt", files)
        self.assertLines(
            files["Order.kt"],
            "import com.acme.shared.Money",
            "import java.time.Instant",
            "val total: Money? = null,",
            "val at: Instant? = null,",
            "val count: Double? = null,",
        )

    def test_name_clash_uses_qualified_name(self):
        files = self.generate(
            spec(
                schemas={
                    "UUID": {"type": "object", "properties": {"v": {"type": "string"}}},
                    "Holder": {"type": "object", "properties": {"id": {"type": "string", "format": "uuid"},
                                                                "u": ref("UUID")}},
                }
            )
        )
        self.assertLines(files["Holder.kt"], "val id: java.util.UUID? = null,", "val u: UUID? = null,")
        self.assertNotIn("import java.util.UUID", files["Holder.kt"])

    def test_external_file_component(self):
        self.write("models/pet.yaml", "Pet:\n  type: object\n  properties:\n    name:\n      type: string\n")
        document = spec(
            paths={"/pets": {"get": {"operationId": "list", "responses": ok({"$ref": "models/pet.yaml#/Pet"})}}}
        )
        files = self.generate(document)
        self.assertIn("Pet.kt", files)
        self.assertLines(files["DefaultClient.kt"], "fun list(): Pet {")

    def test_descriptions_become_kdoc(self):
        files = self.generate(
            spec(schemas={"A": {"type": "object", "description": "An A.\n\nWith */ danger.",
                                "deprecated": True,
                                "properties": {"x": {"type": "string", "description": "The x."}}}})
        )
        self.assertLines(files["A.kt"], "* An A.", "* With *&#47; danger.", "* The x.",
                         '@Deprecated("Deprecated in the OpenAPI specification")')


if __name__ == "__main__":
    unittest.main()
