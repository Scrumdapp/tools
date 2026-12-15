import unittest

from openapidocgen.errors import ConfigError
from openapidocgen.extract import (
    Options,
    extract,
    file_name,
    humanize,
    pluralize,
    sentence_case,
    strip_prefix,
    tag_to_file_name,
)

from .helpers import docs_for, example_spec, load_fixture, one_endpoint, spec_with

ID = {"type": "integer", "format": "int64"}


class NamingTests(unittest.TestCase):
    def test_springdoc_controller_tags_become_plural_sentence_case(self):
        self.assertEqual(tag_to_file_name("checkpoint-session-controller"), "Checkpoint sessions")
        self.assertEqual(tag_to_file_name("checkpoint-names-controller"), "Checkpoint names")
        self.assertEqual(tag_to_file_name("group-user-controller"), "Group users")
        self.assertEqual(tag_to_file_name("tribe-controller"), "Tribes")
        self.assertEqual(tag_to_file_name("category-controller"), "Categories")

    def test_custom_tags_are_kept(self):
        self.assertEqual(tag_to_file_name("Persoonlijke trends"), "Persoonlijke trends")
        self.assertEqual(tag_to_file_name("users"), "Users")
        self.assertEqual(tag_to_file_name("API keys"), "API keys")

    def test_pluralize(self):
        self.assertEqual([pluralize(w) for w in ["user", "names", "box", "day", "entry", "match"]],
                         ["users", "names", "boxes", "days", "entries", "matches"])

    def test_sentence_case_keeps_acronyms(self):
        self.assertEqual(sentence_case("group  JWT Tokens"), "Group JWT tokens")

    def test_humanize_operation_id(self):
        self.assertEqual(humanize("getSessionsBetweenDates"), "Get sessions between dates")
        self.assertEqual(humanize("getSession_1"), "Get session")
        self.assertEqual(humanize("getHTTPStatus"), "Get HTTP status")

    def test_file_name_precedence(self):
        options = Options(file_names={"a-controller": "Override"})
        self.assertEqual(file_name({"tags": ["a-controller"]}, "/x", options), "Override")
        self.assertEqual(
            file_name({"tags": ["a-controller"], "x-doc-file": "Explicit"}, "/x", options), "Explicit"
        )
        self.assertEqual(
            file_name({"tags": ["t"]}, "/x", Options(), {"t": {"x-doc-file": "From tag"}}), "From tag"
        )
        self.assertEqual(file_name({}, "/{groupId}/checkpoint-names", Options()), "Checkpoint names")
        self.assertEqual(file_name({"tags": ["a/b: c"]}, "/x", Options()), "A b c")

    def test_strip_prefix(self):
        self.assertEqual(strip_prefix("/api/users", "/api"), "/users")
        self.assertEqual(strip_prefix("/api/", "/api/"), "/")
        self.assertEqual(strip_prefix("/apix/users", "/api"), "/apix/users")
        self.assertEqual(strip_prefix("/users", ""), "/users")

    def test_service_name(self):
        spec = spec_with({})
        spec["info"]["title"] = "OpenAPI definition"
        with self.assertRaises(ConfigError):
            extract(spec, Options())
        spec["info"]["title"] = "user-service"
        self.assertEqual(extract(spec_with({"/u": {"get": {}}}, info={"title": "user-service"}),
                                 Options())[0].service, "User service")


class ExampleSpecTests(unittest.TestCase):
    def setUp(self):
        self.docs = docs_for(example_spec(), service="Checkpoint service")

    def test_grouping_and_crud_order(self):
        self.assertEqual(list(self.docs), ["Checkpoint names", "Checkpoint sessions", "Checkpoints"])
        sessions = self.docs["Checkpoint sessions"].endpoints
        self.assertEqual(
            [(e.method, e.path) for e in sessions],
            [
                ("GET", "/groups/{groupId}/sessions"),
                ("POST", "/groups/{groupId}/sessions"),
                ("GET", "/groups/{groupId}/sessions/dates"),
                ("GET", "/groups/{groupId}/sessions/months"),
                ("GET", "/groups/{groupId}/sessions/{sessionId}"),
            ],
        )

    def test_springdoc_error_responses_get_default_error_codes(self):
        endpoint = self.docs["Checkpoints"].endpoints[0]
        self.assertEqual(
            [(s.code, s.error_code, s.description) for s in endpoint.status_codes],
            [
                ("200", "-", "succesvol request"),
                ("400", "BAD_REQUEST", ""),
                ("401", "NOT_AUTHORIZED", ""),
                ("403", "ACCESS_DENIED", ""),
                ("404", "NOT_FOUND", ""),
                ("500", "INTERNAL_SERVER_ERROR", ""),
                ("503", "SERVICE_UNAVAILABLE", "service is down"),
            ],
        )

    def test_request_body_and_nullable_response(self):
        patch = self.docs["Checkpoints"].endpoints[1]
        self.assertEqual(patch.method, "PATCH")
        self.assertTrue(patch.has_body)
        fields = {f.name: f for f in patch.body_fields}
        self.assertTrue(fields["userId"].required)
        self.assertFalse(fields["presence"].required)
        self.assertEqual(fields["stars"].validation, "min 0, max 10")
        self.assertEqual(fields["comment"].validation, "max 2000")
        self.assertIn('"presence": "ON_TIME"', patch.example_response)


class EndpointTests(unittest.TestCase):
    def test_title_from_summary_or_operation_id(self):
        explicit = one_endpoint({"summary": "Een ding", "operationId": "getThing"})
        self.assertEqual((explicit.title, explicit.explicit_title), ("Een ding", True))
        derived = one_endpoint({"operationId": "getThing"})
        self.assertEqual((derived.title, derived.explicit_title), ("Get thing", False))
        fallback = one_endpoint({})
        self.assertEqual(fallback.title, "GET /things/{thingId}")

    def test_parameters(self):
        endpoint = one_endpoint({
            "parameters": [
                {"name": "thingId", "in": "path", "required": True, "schema": ID,
                 "description": "Het id van het ding"},
                {"name": "month", "in": "query", "required": True,
                 "schema": {"type": "string", "format": "year-month"}, "example": "2026-10"},
                {"name": "limit", "in": "query", "schema": {"type": "integer", "default": 5}},
                {"name": "X-Trace", "in": "header", "schema": {"type": "string"}},
            ]
        })
        self.assertEqual([(p.name, p.type) for p in endpoint.path_params], [("thingId", "Long")])
        self.assertEqual(endpoint.path_params[0].description, "Het id van het ding")
        self.assertEqual(
            [(p.name, p.type, p.required, p.description) for p in endpoint.query_params],
            [
                ("month", "YearMonth", True, "Format: YYYY-MM"),
                ("limit", "Int", False, "Standaard: `5`"),
            ],
        )
        self.assertEqual(
            endpoint.example_request, "https://scrumd.app/api/things/1?month=2026-10&limit=5"
        )
        self.assertTrue(endpoint.explicit_example_request)

    def test_path_level_parameters_and_string_placeholders(self):
        spec = spec_with({
            "/users/{userId}/things": {
                "parameters": [{"name": "userId", "in": "path", "required": True,
                                "schema": {"type": "string"}}],
                "get": {"operationId": "list"},
            }
        })
        endpoint = list(docs_for(spec).values())[0].endpoints[0]
        self.assertEqual(endpoint.path_params[0].name, "userId")
        self.assertEqual(endpoint.example_request, "https://scrumd.app/api/users/{userId}/things")

    def test_path_param_example_and_base_url(self):
        endpoint = one_endpoint(
            {"parameters": [{"name": "thingId", "in": "path", "required": True,
                             "schema": {"type": "string"}, "example": "@me"}]},
            base_url="http://localhost:3000/",
        )
        self.assertEqual(endpoint.example_request, "http://localhost:3000/things/@me")

    def test_access_extension_and_public_endpoints(self):
        self.assertEqual(
            one_endpoint({"x-access": ["A", "`COACH`: B"]}).access, ["A", "`COACH`: B"]
        )
        self.assertEqual(one_endpoint({"x-access": "- A\n- B\n"}).access, ["A", "B"])
        public = one_endpoint({"security": []})
        self.assertEqual(public.access, ["Geen authenticatie nodig"])
        self.assertNotIn("401", [s.code for s in public.status_codes])

    def test_status_codes(self):
        endpoint = one_endpoint({
            "responses": {
                "201": {"description": "Created"},
                "204": {"description": "Ding verwijderd"},
                "404": {"description": "THING_NOT_FOUND"},
                "409": {"description": "Ding bestaat al", "x-error-code": ["THING_EXISTS", "NAME_TAKEN"]},
                "422": {"description": "Ongeldige invoer"},
                "default": {"description": "Unexpected"},
            }
        }, default_status_codes=False)
        self.assertEqual(
            [(s.code, s.error_code, s.description, s.explicit) for s in endpoint.status_codes],
            [
                ("201", "-", "succesvol request", False),
                ("204", "-", "Ding verwijderd", False),
                ("404", "THING_NOT_FOUND", "", True),
                ("409", "NAME_TAKEN", "Ding bestaat al", True),
                ("409", "THING_EXISTS", "Ding bestaat al", True),
                ("422", "UNPROCESSABLE_ENTITY", "Ongeldige invoer", False),
            ],
        )

    def test_explicit_examples(self):
        endpoint = one_endpoint({
            "requestBody": {"content": {"application/json": {
                "schema": {"type": "object", "properties": {"a": {"type": "string"}}},
                "examples": {"first": {"value": {"a": "hallo"}}},
            }}},
            "responses": {"200": {"description": "OK", "content": {"application/json": {
                "schema": {"type": "object"}, "example": {"ok": True}}}}},
        }, method="post")
        self.assertEqual(endpoint.example_body, '{\n  "a": "hallo"\n}')
        self.assertTrue(endpoint.explicit_example_body)
        self.assertEqual(endpoint.example_response, '{\n  "ok": true\n}')
        self.assertTrue(endpoint.explicit_example_response)

    def test_non_json_and_empty_responses(self):
        endpoint = one_endpoint({
            "requestBody": {"content": {"multipart/form-data": {"schema": {
                "type": "object", "required": ["file"],
                "properties": {"file": {"type": "string", "format": "binary"}}}}}},
            "responses": {"204": {"description": "No Content"}},
        }, method="post")
        self.assertEqual([(f.name, f.type, f.required) for f in endpoint.body_fields],
                         [("file", "File", True)])
        self.assertIsNone(endpoint.example_body)
        self.assertIsNone(endpoint.example_response)

    def test_deprecated_and_ignored(self):
        spec = spec_with({
            "/a": {"get": {"deprecated": True}, "post": {"x-docgen-ignore": True}},
        })
        self.assertEqual(len(extract(spec, Options())[0].endpoints), 1)
        self.assertTrue(extract(spec, Options())[0].endpoints[0].deprecated)
        self.assertEqual(extract(spec, Options(include_deprecated=False)), [])

    def test_yaml_fixture(self):
        docs = docs_for(load_fixture("trends.yaml"), strip_prefix="/api")
        endpoints = docs["Persoonlijke trends"].endpoints
        self.assertEqual(endpoints[0].path, "/groups/{groupId}/trends/{userId}/mood")
        summary = endpoints[1]
        self.assertEqual(summary.example_request, "https://scrumd.app/api/groups/1/trends/@me/summary")
        self.assertEqual(summary.path_params[1].description, "`@me` refereert naar huidige gebruiker")
        self.assertIn(("404", "USER_NOT_FOUND"), [(s.code, s.error_code) for s in summary.status_codes])


if __name__ == "__main__":
    unittest.main()
