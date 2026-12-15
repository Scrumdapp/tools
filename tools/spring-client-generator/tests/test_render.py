from __future__ import annotations

import unittest

from springclientgen.ktypes import Imports, kt, list_of, STRING

from .helpers import TempDirTestCase, ok, ref, spec

PET = {"type": "object", "required": ["name"], "properties": {"name": {"type": "string"}}}


def petstore() -> dict:
    return spec(
        paths={
            "/pets/{id}": {
                "get": {
                    "tags": ["pets"],
                    "operationId": "getPet",
                    "summary": "Get a pet",
                    "parameters": [
                        {"name": "id", "in": "path", "required": True, "schema": {"type": "integer", "format": "int64"},
                         "description": "Pet id"},
                        {"name": "fields", "in": "query", "explode": False,
                         "schema": {"type": "array", "items": {"type": "string"}}},
                        {"name": "X-Trace", "in": "header", "schema": {"type": "string"}},
                    ],
                    "responses": ok(ref("Pet")),
                },
                "delete": {
                    "tags": ["pets"],
                    "operationId": "deletePet",
                    "deprecated": True,
                    "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                    "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {
                        "reason": {"type": "string"}}}}}},
                    "responses": {"204": {"description": "gone"}},
                },
            },
            "/pets": {
                "post": {
                    "tags": ["pets"],
                    "operationId": "createPet",
                    "requestBody": {"required": True, "content": {"application/json": {"schema": ref("Pet")}}},
                    "responses": {"201": {"description": "created", "content": {"application/json": {"schema": ref("Pet")}}}},
                },
                "trace": {"tags": ["pets"], "operationId": "tracePets", "responses": ok()},
            },
        },
        schemas={"Pet": PET},
        servers=[{"url": "https://{env}.example.com/api", "variables": {"env": {"default": "prod"}}}],
    )


class ImportsTests(unittest.TestCase):
    def test_imports_and_conflicts(self):
        imports = Imports("com.example", {"Local"})
        self.assertEqual(imports.type(list_of(STRING.as_nullable())), "List<String?>")
        self.assertEqual(imports.name("java.util.UUID"), "UUID")
        self.assertEqual(imports.name("com.other.UUID"), "com.other.UUID")
        self.assertEqual(imports.name("com.example.Pet"), "Pet")
        self.assertEqual(imports.name("com.lib.Local"), "com.lib.Local")
        self.assertEqual(imports.type(kt("kotlin.collections.Map", STRING, kt("kotlin.Any", nullable=True))),
                         "Map<String, Any?>")
        self.assertEqual(imports.render(), ["import java.util.UUID"])


class RestClientRenderTests(TempDirTestCase):
    def test_rest_client_methods(self):
        files = self.generate(petstore())
        client = files["PetsClient.kt"]
        self.assertLines(
            client,
            "class PetsClient(private val restClient: RestClient) {",
            "* Get a pet",
            "* `GET /pets/{id}`",
            "* @param id Pet id",
            "fun getPet(id: Long, fields: List<String>? = null, xTrace: String? = null): Pet {",
            "return restClient.get()",
            'val uriVariables = mutableMapOf<String, Any?>("id" to id)',
            'uriBuilder.path("/pets/{id}")',
            'uriBuilder.addQueryParam(uriVariables, "fields", fields, explode = false)',
            "uriBuilder.build(uriVariables)",
            '.headers { httpHeaders ->',
            'httpHeaders.addHeader("X-Trace", xTrace)',
            ".accept(MediaType.APPLICATION_JSON)",
            ".retrieve()",
            ".body<Pet>()",
            '?: throw IllegalStateException("Empty response body for GET /pets/{id}")',
            "import org.springframework.web.client.body",
        )
        # Request bodies on DELETE need the generic method() entry point.
        self.assertLines(
            client,
            '@Deprecated("Deprecated in the OpenAPI specification")',
            "fun deletePet(id: Int, body: DeletePetRequest? = null): Unit {",
            "restClient.method(HttpMethod.DELETE)",
            "if (body != null) {",
            "this.contentType(MediaType.APPLICATION_JSON)",
            "this.body(body)",
            ".toBodilessEntity()",
        )
        self.assertLines(
            client,
            "fun createPet(pet: Pet): Pet {",
            ".contentType(MediaType.APPLICATION_JSON)",
            ".body(pet)",
            "restClient.method(HttpMethod.TRACE)",
        )
        self.assertIn("ApiSupport.kt", files)
        self.assertNotIn("deepObjectPairs", files["ApiSupport.kt"])

    def test_response_entity(self):
        client = self.generate(petstore(), response_entity=True)["PetsClient.kt"]
        self.assertLines(
            client,
            "fun deletePet(id: Int, body: DeletePetRequest? = null): ResponseEntity<Void> {",
            "return restClient.method(HttpMethod.DELETE)",
            ".toEntity<Pet>()",
            "import org.springframework.web.client.toEntity",
        )

    def test_configuration(self):
        files = self.generate(petstore(), name="Pet Shop")
        config = files["PetShopClientConfiguration.kt"]
        self.assertLines(
            config,
            "package com.example.api",
            "@Configuration(proxyBeanMethods = false)",
            "class PetShopClientConfiguration {",
            "fun petShopRestClient(",
            '@Value("\\${pet-shop.base-url:https://prod.example.com/api}") baseUrl: String,',
            "): RestClient = builder.getIfAvailable { RestClient.builder() }.baseUrl(baseUrl).build()",
            'fun petShopPetsClient(@Qualifier("petShopRestClient") restClient: RestClient): PetsClient =',
            "PetsClient(restClient)",
        )
        self.assertNotIn(
            "PetShopClientConfiguration.kt", self.generate(petstore(), name="Pet Shop", configuration=False)
        )

    def test_base_url_property_override(self):
        config = self.generate(petstore(), base_url_property="shop.url")["TestAPIClientConfiguration.kt"]
        self.assertIn('"\\${shop.url:https://prod.example.com/api}"', config)

    def test_deep_object_support_only_when_needed(self):
        document = spec(paths={"/x": {"get": {"operationId": "find", "parameters": [
            {"name": "filter", "in": "query", "style": "deepObject", "schema": {"type": "object",
             "properties": {"min_age": {"type": "integer"}}}},
            {"name": "ids", "in": "query", "style": "spaceDelimited", "explode": False,
             "schema": {"type": "array", "items": {"type": "integer"}}},
        ], "responses": ok()}}})
        files = self.generate(document)
        self.assertLines(
            files["DefaultClient.kt"],
            'uriBuilder.addQueryParam(uriVariables, "filter", filter, deepObject = true)',
            'uriBuilder.addQueryParam(uriVariables, "ids", ids, explode = false, delimiter = " ")',
        )
        self.assertIn("internal fun deepObjectPairs", files["ApiSupport.kt"])
        self.assertIn("import kotlin.reflect.full.primaryConstructor", files["ApiSupport.kt"])

    def test_form_and_multipart_bodies(self):
        document = spec(paths={
            "/form": {"post": {"operationId": "submit", "requestBody": {"content": {
                "application/x-www-form-urlencoded": {"schema": {"type": "object", "required": ["a"], "properties": {
                    "a": {"type": "integer"}, "tags": {"type": "object", "additionalProperties": {"type": "string"}}}},
                    "encoding": {"tags": {"style": "deepObject"}}}}}, "responses": ok()}},
            "/upload": {"post": {"operationId": "upload", "requestBody": {"content": {
                "multipart/form-data": {"schema": {"type": "object", "properties": {
                    "file": {"type": "string", "format": "binary"}, "meta": {"type": "object", "properties": {
                        "x": {"type": "string"}}}}}, "encoding": {"meta": {"contentType": "application/json"}}}}},
                "responses": ok()}},
        })
        client = self.generate(document)["DefaultClient.kt"]
        self.assertLines(
            client,
            "val form = LinkedMultiValueMap<String, String>()",
            'form.addFormField("a", a)',
            'form.addFormField("tags", tags, deepObject = true)',
            ".contentType(MediaType.APPLICATION_FORM_URLENCODED)",
            ".body(form)",
            "fun upload(file: Resource? = null, meta: UploadMeta? = null): Unit {",
            "val parts = LinkedMultiValueMap<String, Any>()",
            'parts.addPart("file", file)',
            'parts.addPart("meta", meta, "application/json")',
            ".contentType(MediaType.MULTIPART_FORM_DATA)",
        )

    def test_custom_media_types(self):
        document = spec(paths={"/x": {"patch": {"operationId": "patch", "requestBody": {"required": True, "content": {
            "application/merge-patch+json": {"schema": {"type": "object", "properties": {"a": {"type": "string"}}}}}},
            "responses": ok({"type": "string"}, "application/hal+json")}}})
        client = self.generate(document)["DefaultClient.kt"]
        self.assertLines(
            client,
            '.accept(MediaType.parseMediaType("application/hal+json"))',
            '.contentType(MediaType.parseMediaType("application/merge-patch+json"))',
        )


class HttpInterfaceRenderTests(TempDirTestCase):
    def test_interface(self):
        files = self.generate(petstore(), style="http-interface")
        self.assertNotIn("ApiSupport.kt", files)
        api = files["PetsApi.kt"]
        self.assertLines(
            api,
            "@HttpExchange",
            "interface PetsApi {",
            '@GetExchange(url = "/pets/{id}", accept = ["application/json"])',
            '@PathVariable("id") id: Long,',
            '@RequestParam(name = "fields", required = false) fields: List<String>? = null,',
            '@RequestHeader(name = "X-Trace", required = false) xTrace: String? = null,',
            "): Pet",
            '@HttpExchange(url = "/pets/{id}", method = "DELETE", contentType = "application/json")',
            "@RequestBody(required = false) body: DeletePetRequest? = null,",
            '@PostExchange(url = "/pets", contentType = "application/json", accept = ["application/json"])',
            "fun createPet(@RequestBody pet: Pet): Pet",
            '@HttpExchange(url = "/pets", method = "TRACE")',
        )
        config = files["TestAPIClientConfiguration.kt"]
        self.assertLines(
            config,
            'fun testAPIProxyFactory(@Qualifier("testAPIRestClient") restClient: RestClient): HttpServiceProxyFactory {',
            "conversionService.addConverter(Any::class.java, String::class.java, Converter<Any, String> { it.toString() })",
            ".conversionService(conversionService)",
            'fun testAPIPetsApi(@Qualifier("testAPIProxyFactory") factory: HttpServiceProxyFactory): PetsApi =',
            "factory.createClient(PetsApi::class.java)",
        )

    def test_interface_parameters(self):
        document = spec(paths={
            "/x": {"post": {"operationId": "send", "parameters": [
                {"name": "sid", "in": "cookie", "schema": {"type": "string"}},
                {"name": "q", "in": "query", "schema": {"type": "object", "additionalProperties": {"type": "string"}}},
            ], "requestBody": {"content": {"multipart/form-data": {"schema": {"type": "object", "properties": {
                "file": {"type": "string", "format": "binary"}}}}}}, "responses": ok()}},
            "/y": {"post": {"operationId": "form", "requestBody": {"content": {"application/x-www-form-urlencoded": {
                "schema": {"type": "object", "required": ["n"], "properties": {"n": {"type": "integer"}}}}}},
                "responses": ok()}},
        })
        api = self.generate(document, style="http-interface", response_entity=True)["DefaultApi.kt"]
        self.assertLines(
            api,
            '@CookieValue(name = "sid", required = false) sid: String? = null,',
            '@RequestParam(name = "q", required = false) q: Map<String, String> = emptyMap(),',
            '@RequestPart(name = "file", required = false) file: Resource? = null,',
            "): ResponseEntity<Void>",
            'fun form(@RequestParam(name = "n") n: Int): ResponseEntity<Void>',
            '@PostExchange(url = "/y", contentType = "application/x-www-form-urlencoded")',
        )


if __name__ == "__main__":
    unittest.main()
