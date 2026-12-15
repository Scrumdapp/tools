import unittest

from openapidocgen.document import (
    format_table,
    merge_document,
    parse_document,
    parse_table,
    split_row,
)

from .helpers import FIXTURES, docs_for, example_spec, load_fixture, spec_with

DATE = "2026-12-15"


def trends_endpoints():
    return docs_for(load_fixture("trends.yaml"), strip_prefix="/api")["Persoonlijke trends"].endpoints


def existing_trends() -> str:
    return (FIXTURES / "existing-trends.md").read_text(encoding="utf-8")


def section(text: str, heading: str) -> str:
    start = text.index(f"## {heading}\n")
    end = text.find("\n## ", start + 1)
    return text[start:] if end == -1 else text[start:end]


class TableTests(unittest.TestCase):
    def test_split_row_keeps_escaped_pipes(self):
        self.assertEqual(split_row(r"| a | [[x\|y]] | |"), ["a", r"[[x\|y]]", ""])

    def test_parse_table(self):
        rows, before, after = parse_table(["intro", "", "| A | B |", "| - | --- |", "| 1 | 2 |", "", "note"])
        self.assertEqual(rows, [["1", "2"]])
        self.assertEqual(before, ["intro"])
        self.assertEqual(after, ["note"])

    def test_format_table_pads_columns(self):
        self.assertEqual(
            format_table(["A", "Long header"], [["value", "x"]]),
            ["| A     | Long header |", "| ----- | ----------- |", "| value | x           |"],
        )


class NewFileTests(unittest.TestCase):
    def setUp(self):
        docs = docs_for(example_spec(), service="Checkpoint service")
        self.result = merge_document(docs["Checkpoints"].endpoints, None, date=DATE, author="Ik")
        self.text = self.result.text

    def test_frontmatter(self):
        self.assertTrue(self.text.startswith(
            "---\nTemplate versie: v1\nDatum introductie: 2026-12-15\nLaatste update: 2026-12-15\n"
            "Auteur(s): Ik\nReviewer(s):\npull request log:\n---\n\n## "
        ))

    def test_template_shape(self):
        patch = section(self.text, "Patch checkpoint")
        expected_order = [
            "### %% fold %% #PATCH /groups/{groupId}/checkpoints",
            "**Beschrijving:**", "**Toegang:**", "**Path parameters:**",
            "**Voorbeeld request:**", "**Request body:**", "**Voorbeeld request body:**",
            "**Voorbeeld response:**", "**Response status codes:**",
        ]
        positions = [patch.index(marker) for marker in expected_order]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("| userId       | Long      | Ja        |", patch)
        self.assertIn("```\nhttps://scrumd.app/api/groups/1/checkpoints\n```", patch)
        self.assertEqual(self.result.added, [
            "GET /groups/{groupId}/checkpoints", "PATCH /groups/{groupId}/checkpoints",
        ])

    def test_query_table_has_required_column(self):
        get = section(self.text, "Get checkpoints")
        self.assertIn("| Parameter naam | Parameter type | Verplicht | Toelichting |", get)
        self.assertIn("| session        | Long           | Nee       |             |", get)

    def test_regenerating_is_idempotent(self):
        docs = docs_for(example_spec(), service="Checkpoint service")
        again = merge_document(docs["Checkpoints"].endpoints, self.text, date="2027-01-01")
        self.assertEqual(again.text, self.text)
        self.assertEqual((again.added, again.updated), ([], []))

    def test_no_body_response(self):
        spec = spec_with({"/a": {"delete": {"responses": {"204": {"description": "No Content"}}}}})
        text = merge_document(list(docs_for(spec).values())[0].endpoints, None, date=DATE).text
        self.assertIn("**Voorbeeld response:**\nGeen response body.\n", text)

    def test_deprecated_callout(self):
        spec = spec_with({"/a": {"get": {"deprecated": True, "description": "Oud."}}})
        text = merge_document(list(docs_for(spec).values())[0].endpoints, None, date=DATE).text
        self.assertIn("**Beschrijving:**\n> [!warning] Deprecated\n> Deze endpoint wordt uitgefaseerd.\n\nOud.\n", text)


class MergeTests(unittest.TestCase):
    def setUp(self):
        self.result = merge_document(trends_endpoints(), existing_trends(), date=DATE)
        self.text = self.result.text
        self.mood = section(self.text, "Toon de gemiddelde sterren")

    def test_properties_are_kept_and_update_date_bumped(self):
        self.assertIn("Datum introductie: 2026-10-28\nLaatste update: 2026-12-15\n", self.text)
        self.assertIn("Auteur(s): Test Auteur\nReviewer(s): Test Reviewer\n", self.text)
        self.assertIn("pull request log:\n  - https://example.com/pull/4\n---\n\n## ", self.text)

    def test_hand_written_title_description_and_access_are_kept(self):
        self.assertIn(
            "**Beschrijving:**\nVraag de sterren op die een gebruiker heeft ingevoerd.\n\n"
            "> [!Caution] Sterren worden altijd weergegeven in een schaal van 0 tot 10.\n",
            self.mood,
        )
        self.assertIn("**Toegang:**\n- Gebruiker moet toegang hebben tot de groep\n"
                      "- `COACH`: Toegang tot elke gebruiker in de groep\n", self.mood)

    def test_spec_title_and_access_win_when_present(self):
        summary = section(self.text, "Algemene trends overzicht")
        self.assertIn("- `STUDENT`: Alleen toegang tot eigen summary", summary)

    def test_tables_follow_spec_but_keep_explanations(self):
        self.assertIn("| userId         | Long           | `@me` refereert naar huidige gebruiker |", self.mood)
        self.assertNotIn("removedId", self.mood)
        self.assertIn("| fromDate       | Date           | Ja        | Format: YYYY-MM-DD |", self.mood)
        self.assertIn("\n\nBeide data zijn verplicht.\n", self.mood)

    def test_examples_are_kept_unless_the_spec_has_explicit_ones(self):
        self.assertIn("trends/@me/mood?fromDate=2026-09-01&toDate=2026-10-28", self.mood)
        self.assertIn('"average": 8, // gemiddelde', self.mood)
        summary = section(self.text, "Algemene trends overzicht")
        self.assertIn('"average": 3.8', summary)

    def test_status_codes_keep_curated_rows(self):
        self.assertIn("| 404       | USER_NOT_FOUND        |                      |", self.mood)
        self.assertNotIn("NOT_FOUND             |", self.mood.replace("USER_NOT_FOUND", ""))
        self.assertIn("| 418       | TEAPOT                | handmatig toegevoegd |", self.mood)
        self.assertIn("| 403       | ACCESS_DENIED", self.mood)

    def test_unimplemented_endpoints_are_kept_and_reported(self):
        self.assertIn("## Gepland: export\n\n### %% fold %% #GET /groups/{groupId}/trends/export\n", self.text)
        self.assertEqual(self.result.kept, ["GET /groups/{groupId}/trends/export"])
        self.assertEqual(self.result.added, ["GET /groups/{groupId}/trends/{userId}/summary"])
        self.assertEqual(self.result.updated, ["GET /groups/{groupId}/trends/{userId}/mood"])

    def test_existing_order_is_kept_and_new_endpoints_slot_in(self):
        titles = [line for line in self.text.splitlines() if line.startswith("## ")]
        self.assertEqual(titles, [
            "## Toon de gemiddelde sterren",
            "## Gepland: export",
            "## Algemene trends overzicht",
        ])

    def test_new_endpoint_is_inserted_before_later_routes(self):
        spec = spec_with({
            "/a": {"get": {"operationId": "listA"}, "post": {"operationId": "createA"}},
            "/a/{id}": {"get": {"operationId": "getA"}},
        })
        endpoints = list(docs_for(spec).values())[0].endpoints
        existing = merge_document([endpoints[0], endpoints[2]], None, date=DATE).text
        merged = merge_document(endpoints, existing, date=DATE).text
        titles = [line for line in merged.splitlines() if line.startswith("## ")]
        self.assertEqual(titles, ["## List a", "## Create a", "## Get a"])

    def test_sort_reorders_everything(self):
        result = merge_document(trends_endpoints(), existing_trends(), date=DATE, sort=True)
        titles = [line for line in result.text.splitlines() if line.startswith("## ")]
        self.assertEqual(titles, [
            "## Gepland: export",
            "## Toon de gemiddelde sterren",
            "## Algemene trends overzicht",
        ])

    def test_prune_removes_unimplemented_endpoints(self):
        result = merge_document(trends_endpoints(), existing_trends(), date=DATE, prune=True)
        self.assertNotIn("Gepland: export", result.text)
        self.assertEqual(result.removed, ["GET /groups/{groupId}/trends/export"])

    def test_second_run_is_stable_and_keeps_date(self):
        again = merge_document(trends_endpoints(), self.text, date="2027-02-02")
        self.assertEqual(again.text, self.text)


class ParseTests(unittest.TestCase):
    def test_unknown_blocks_and_free_sections_are_kept(self):
        spec = spec_with({"/a": {"get": {"operationId": "a"}, "post": {"operationId": "b"}}})
        endpoints = list(docs_for(spec).values())[0].endpoints
        first = merge_document(endpoints, None, date=DATE).text
        edited = first.replace(
            "**Toegang:**\n", "**Toegang:**\n- iedereen\n\n**Combinaties:**\n1. `a`\n", 1
        ) + "\n## Notities\n\nVrije tekst.\n"
        edited = edited.replace("---\n\n## Get", "---\n\nIntro tekst.\n\n## Get", 1)
        merged = merge_document(endpoints, edited, date="2027-01-01").text
        self.assertEqual(merged, edited)

    def test_inline_label_content_and_code_fences(self):
        doc = parse_document(
            "## T\n\n### %% fold %% #GET /x\n\n**Beschrijving:** Inline tekst\n\n"
            "**Voorbeeld response:**\n```json\n**Toegang:**\n## niet een kop\n```\n"
            "**Let op** dit is proza\n"
        )
        self.assertEqual(len(doc.sections), 1)
        blocks = {b.label: b.lines for b in doc.sections[0].blocks}
        self.assertEqual(blocks["Beschrijving"], ["Inline tekst"])
        self.assertEqual(
            blocks["Voorbeeld response"],
            ["```json", "**Toegang:**", "## niet een kop", "```", "**Let op** dit is proza"],
        )
        self.assertEqual(doc.sections[0].key, "GET /x")

    def test_path_parameter_names_do_not_matter_for_matching(self):
        spec = spec_with({"/u/{userId}": {"get": {"operationId": "get"}}})
        endpoints = list(docs_for(spec).values())[0].endpoints
        existing = "## Gebruiker\n\n### %% fold %% #GET /u/{id}\n\n**Beschrijving:**\nHallo\n"
        result = merge_document(endpoints, existing, date=DATE)
        self.assertEqual(result.kept, [])
        self.assertIn("## Gebruiker\n", result.text)
        self.assertIn("#GET /u/{userId}", result.text)
        self.assertFalse(result.text.startswith("---"))  # no properties invented


if __name__ == "__main__":
    unittest.main()
