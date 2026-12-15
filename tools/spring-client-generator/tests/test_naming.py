from __future__ import annotations

import unittest

from springclientgen.naming import (
    NameRegistry,
    camel_case,
    class_name,
    constant_case,
    doc_comment,
    escape_identifier,
    kebab_case,
    kotlin_string,
    pascal_case,
    split_words,
)


class NamingTests(unittest.TestCase):
    def test_split_words(self):
        self.assertEqual(split_words("X-Request-ID"), ["X", "Request", "ID"])
        self.assertEqual(split_words("URLPath"), ["URL", "Path"])
        self.assertEqual(split_words("pet_id"), ["pet", "id"])
        self.assertEqual(split_words("v2Users"), ["v2", "Users"])

    def test_pascal_case_keeps_valid_names(self):
        self.assertEqual(pascal_case("PetDTO"), "PetDTO")
        self.assertEqual(pascal_case("pet_status"), "PetStatus")
        self.assertEqual(pascal_case("pet-store api"), "PetStoreApi")
        self.assertEqual(pascal_case("1password"), "N1password")
        self.assertEqual(pascal_case("@@@"), "Unnamed")

    def test_camel_case(self):
        self.assertEqual(camel_case("pet_id"), "petId")
        self.assertEqual(camel_case("petId"), "petId")
        self.assertEqual(camel_case("X-Request-ID"), "xRequestID")
        self.assertEqual(camel_case("URLPath"), "urlPath")
        self.assertEqual(camel_case("@type"), "type")
        self.assertEqual(camel_case("123abc"), "_123abc")
        self.assertEqual(camel_case(""), "value")

    def test_constant_case(self):
        self.assertEqual(constant_case("in-review"), "IN_REVIEW")
        self.assertEqual(constant_case("inReview"), "IN_REVIEW")
        self.assertEqual(constant_case(""), "EMPTY")
        self.assertEqual(constant_case("1st"), "_1ST")

    def test_class_name_avoids_shadowing_builtins(self):
        self.assertEqual(class_name("String"), "StringModel")
        self.assertEqual(class_name("map"), "MapModel")
        self.assertEqual(class_name("Pet"), "Pet")

    def test_kebab_case(self):
        self.assertEqual(kebab_case("Swagger Petstore"), "swagger-petstore")

    def test_escape_identifier(self):
        self.assertEqual(escape_identifier("in"), "`in`")
        self.assertEqual(escape_identifier("value"), "value")
        self.assertEqual(escape_identifier("_"), "`_`")

    def test_kotlin_string_escapes_templates_and_quotes(self):
        self.assertEqual(kotlin_string('a"b$c\\d\n'), '"a\\"b\\$c\\\\d\\n"')
        self.assertEqual(kotlin_string("\x01"), '"\\u0001"')

    def test_doc_comment_cannot_be_closed_by_user_text(self):
        lines = doc_comment(["", "Danger */ here /* too", ""])
        self.assertEqual(lines, ["/**", " * Danger *&#47; here &#47;* too", " */"])
        self.assertEqual(doc_comment(["", "  "]), [])

    def test_registry(self):
        registry = NameRegistry({"taken"})
        self.assertEqual(registry.reserve("taken"), "taken2")
        self.assertEqual(registry.reserve("taken"), "taken3")
        self.assertEqual(registry.reserve("free"), "free")

    def test_case_insensitive_registry(self):
        registry = NameRegistry(case_insensitive=True)
        self.assertEqual(registry.reserve("Pet"), "Pet")
        self.assertEqual(registry.reserve("PET"), "PET2")
        self.assertIn("pet", registry)


if __name__ == "__main__":
    unittest.main()
