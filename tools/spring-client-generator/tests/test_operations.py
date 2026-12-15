from __future__ import annotations

import unittest

from springclientgen.ktypes import RESOURCE

from .helpers import TempDirTestCase, ok, ref, spec

PET = {"type": "object", "properties": {"name": {"type": "string"}}}


class OperationTests(TempDirTestCase):
    def services(self, document: dict, **options):
        return {service.name: service for service in self.api(document, **options).services}

    def operation(self, document: dict, **options):
        services = list(self.api(document, **options).services)
        return services[0].operations[0]

    def test_grouping_by_tag_and_naming(self):
        document = spec(
            paths={
                "/pets": {"get": {"tags": ["pet store"], "operationId": "list_pets", "responses": ok()}},
                "/pets/{id}/photos": {"get": {"tags": ["pet store"], "responses": ok()}},
                "/health": {"get": {"responses": ok()}},
                "/twice": {"get": {"tags": ["pet store"], "operationId": "listPets", "responses": ok()}},
            },
            tags=[{"name": "pet store", "description": "Pets!"}],
        )
        services = self.services(document)
        self.assertEqual(set(services), {"PetStoreClient", "DefaultClient"})
        names = [op.name for op in services["PetStoreClient"].operations]
        self.assertEqual(names, ["listPets", "getPetsByIdPhotos", "listPets2"])
        self.assertEqual(services["PetStoreClient"].description, "Pets!")

    def test_single_group_and_tag_filters(self):
        document = spec(
            paths={
                "/a": {"get": {"tags": ["a"], "responses": ok()}},
                "/b": {"get": {"tags": ["b"], "responses": ok()}},
                "/c": {"get": {"tags": ["internal", "a"], "responses": ok()}},
            }
        )
        self.assertEqual(list(self.services(document, group_by="single")), ["TestAPIClient"])
        self.assertEqual(list(self.services(document, group_by="single", name="Shop")), ["ShopClient"])
        services = self.services(document, include_tags=["a"], exclude_tags=["internal"])
        self.assertEqual(list(services), ["AClient"])
        self.assertEqual(len(services["AClient"].operations), 1)

    def test_parameters(self):
        document = spec(
            paths={
                "/items/{item-id}": {
                    "parameters": [
                        {"name": "item-id", "in": "path", "schema": {"type": "integer", "format": "int64"}},
                        {"name": "limit", "in": "query", "schema": {"type": "integer"}},
                    ],
                    "get": {
                        "parameters": [
                            {"name": "limit", "in": "query", "required": True, "schema": {"type": "integer"}},
                            {"name": "X-Trace", "in": "header", "schema": {"type": "string"}},
                            {"name": "Accept", "in": "header", "schema": {"type": "string"}},
                            {"name": "sid", "in": "cookie", "schema": {"type": "string"}},
                            {"name": "sort", "in": "query", "content": {"application/json": {"schema": {"type": "string"}}}},
                        ],
                        "responses": ok(),
                    },
                }
            }
        )
        op = self.operation(document)
        params = {p.wire_name: p for p in op.parameters}
        self.assertNotIn("Accept", params)
        self.assertEqual(params["item-id"].name, "itemId")
        self.assertTrue(params["item-id"].required)
        self.assertTrue(params["limit"].required, "operation level overrides path level")
        self.assertTrue(params["X-Trace"].type.nullable)
        self.assertEqual(params["sid"].location, "cookie")
        self.assertEqual(params["sort"].type.simple, "String")

    def test_parameter_names_avoid_generated_locals(self):
        document = spec(
            paths={"/x": {"get": {"parameters": [{"name": "uriBuilder", "in": "query", "schema": {"type": "string"}},
                                                 {"name": "uri_builder", "in": "header", "schema": {"type": "string"}}],
                                  "responses": ok()}}}
        )
        names = [p.name for p in self.operation(document).parameters]
        self.assertEqual(names, ["uriBuilder2", "uriBuilder3"])

    def test_inline_parameter_enum(self):
        document = spec(
            paths={"/x": {"get": {"operationId": "find", "parameters": [
                {"name": "sort", "in": "query", "schema": {"type": "string", "enum": ["asc", "desc"]}}],
                "responses": ok()}}}
        )
        self.assertIn("FindSort.kt", self.generate(document))

    def test_json_body(self):
        document = spec(
            paths={"/pets": {"post": {"operationId": "create", "requestBody": {
                "required": True, "content": {"application/json": {"schema": ref("Pet")}}}, "responses": ok()}}},
            schemas={"Pet": PET},
        )
        body = self.operation(document).body
        self.assertEqual(body.kind, "json")
        self.assertEqual(body.parameter.name, "pet")
        self.assertFalse(body.parameter.type.nullable)

    def test_optional_inline_body(self):
        document = spec(
            paths={"/pets": {"post": {"operationId": "create", "requestBody": {
                "content": {"application/vnd.api+json": {"schema": PET}}}, "responses": ok()}}}
        )
        body = self.operation(document).body
        self.assertEqual(body.kind, "json")
        self.assertEqual(body.parameter.name, "body")
        self.assertEqual(body.parameter.type.simple, "CreateRequest")
        self.assertTrue(body.parameter.type.nullable)

    def test_body_media_type_preference(self):
        document = spec(
            paths={"/x": {"post": {"requestBody": {"content": {
                "application/xml": {"schema": PET},
                "application/json": {"schema": PET},
            }}, "responses": ok()}}}
        )
        self.assertEqual(self.operation(document).body.content_type, "application/json")

    def test_multipart_and_form_fields(self):
        upload = {
            "type": "object",
            "required": ["file"],
            "properties": {
                "file": {"type": "string", "format": "binary"},
                "files": {"type": "array", "items": {"type": "string", "format": "binary"}},
                "raw": {"type": "string", "contentMediaType": "application/octet-stream"},
                "meta": ref("Pet"),
            },
        }
        document = spec(
            paths={
                "/upload": {"post": {"requestBody": {"content": {"multipart/form-data": {
                    "schema": upload, "encoding": {"meta": {"contentType": "application/json"}}}}},
                    "responses": ok()}},
                "/form": {"put": {"requestBody": {"content": {"application/x-www-form-urlencoded": {
                    "schema": PET, "encoding": {"name": {"style": "deepObject"}}}}}, "responses": ok()}},
            },
            schemas={"Pet": PET},
        )
        service = list(self.api(document).services)[0]
        upload_op, form_op = service.operations
        fields = {f.wire_name: f for f in upload_op.body.fields}
        self.assertEqual(upload_op.body.kind, "multipart")
        self.assertEqual(fields["file"].type, RESOURCE)
        self.assertEqual(fields["files"].type.args[0], RESOURCE)
        self.assertEqual(fields["raw"].type.as_nullable(False), RESOURCE)
        self.assertEqual(fields["meta"].content_type, "application/json")
        self.assertEqual(form_op.body.kind, "form")
        self.assertEqual(form_op.body.fields[0].style, "deepObject")

    def test_binary_and_text_bodies(self):
        document = spec(
            paths={
                "/bin": {"put": {"requestBody": {"required": True, "content": {"application/octet-stream": {}}},
                                 "responses": ok()}},
                "/txt": {"put": {"requestBody": {"required": True, "content": {"text/plain": {}}},
                                 "responses": ok()}},
            }
        )
        ops = list(self.api(document).services)[0].operations
        self.assertEqual(ops[0].body.parameter.type.simple, "ByteArray")
        self.assertEqual(ops[1].body.parameter.type.simple, "String")

    def test_response_selection(self):
        document = spec(
            paths={
                "/a": {"get": {"responses": {
                    "404": {"description": "x", "content": {"application/json": {"schema": {"type": "integer"}}}},
                    "201": {"description": "x", "content": {"application/json": {"schema": ref("Pet")}}},
                    "204": {"description": "nothing"},
                }}},
                "/b": {"get": {"responses": {"default": {"description": "x", "content": {
                    "application/json": {"schema": {"type": "string"}}}}}}},
                "/c": {"delete": {"responses": {"204": {"description": "gone"}}}},
                "/d": {"get": {"responses": {"2XX": {"description": "x", "content": {
                    "image/png": {"schema": {"type": "string", "format": "binary"}}}}}}},
                "/e": {"get": {"responses": {"200": {"description": "x", "content": {"text/csv": {}}}}}},
                "/f": {"get": {"responses": {"200": {"description": "x", "content": {"application/json": {}}}}}},
            },
            schemas={"Pet": PET},
        )
        ops = list(self.api(document).services)[0].operations
        self.assertEqual(ops[0].response.type.simple, "Pet")
        self.assertTrue(ops[0].response.type.nullable, "a body-less 204 makes the result nullable")
        self.assertEqual(ops[1].response.type.simple, "String")
        self.assertIsNone(ops[2].response.type)
        self.assertEqual(ops[3].response.type.simple, "ByteArray")
        self.assertEqual(ops[3].response.content_type, "image/png")
        self.assertEqual(ops[4].response.type.simple, "String")
        self.assertEqual(ops[5].response.type.simple, "Any")

    def test_query_styles_and_warnings(self):
        array = {"type": "array", "items": {"type": "string"}}
        document = spec(
            paths={"/x": {"get": {"operationId": "find", "parameters": [
                {"name": "a", "in": "query", "style": "pipeDelimited", "explode": False, "schema": array},
                {"name": "b", "in": "query", "style": "deepObject", "schema": {"type": "object"}},
                {"name": "c", "in": "query", "style": "matrix", "schema": {"type": "string"}},
            ], "responses": ok()}}}
        )
        api = self.api(document)
        params = {p.wire_name: p for p in api.services[0].operations[0].parameters}
        self.assertEqual(params["a"].style, "pipeDelimited")
        self.assertFalse(params["a"].explode)
        self.assertEqual(params["b"].style, "deepObject")
        self.assertEqual(params["c"].style, "form")
        self.assertTrue(any("'matrix'" in w for w in api.warnings))

        http = self.api(document, style="http-interface")
        self.assertTrue(any("deepObject parameter b" in w for w in http.warnings))
        self.assertTrue(any("explode: false" in w for w in http.warnings))

    def test_path_item_refs_and_parameter_refs(self):
        document = spec(
            paths={"/x": {"$ref": "#/components/pathItems/X"}},
            components={
                "pathItems": {"X": {"get": {"operationId": "x", "parameters": [{"$ref": "#/components/parameters/P"}],
                                            "responses": {"200": {"$ref": "#/components/responses/R"}}}}},
                "parameters": {"P": {"name": "p", "in": "query", "schema": {"type": "boolean"}}},
                "responses": {"R": {"description": "r", "content": {"application/json": {"schema": {"type": "integer"}}}}},
            },
        )
        op = self.operation(document)
        self.assertEqual(op.parameters[0].wire_name, "p")
        self.assertEqual(op.response.type.simple, "Int")


if __name__ == "__main__":
    unittest.main()
