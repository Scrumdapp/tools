from __future__ import annotations

import unittest

from pgrollgen.javasrc import SourceParser, render_tokens, tokenize


class TokenizerTests(unittest.TestCase):
    def test_comments_strings_and_annotations(self):
        text = '''
        // line comment
        /* block comment */
        @Table(name = "x", indexes = {@Index(columnList = "a, b")})
        class Foo {}
        '''
        parser = SourceParser(text, kotlin=False)
        types = parser.parse_java()
        self.assertEqual(len(types), 1)
        table = types[0].annotations[0]
        self.assertEqual(table.simple_name, "Table")
        self.assertEqual(table.get("name"), "x")
        indexes = table.get("indexes")
        self.assertIsInstance(indexes, list)
        self.assertEqual(indexes[0].simple_name, "Index")


class JavaParserTests(unittest.TestCase):
    def test_fields_relations_and_inheritance(self):
        text = '''
        package example;
        import jakarta.persistence.*;
        @Entity
        @Table(name = "MY_TABLE", uniqueConstraints = {
            @UniqueConstraint(name = "uk_x", columnNames = {"a", "b"})
        })
        public class MyEntity extends BaseEntity {
            @Id @GeneratedValue(strategy = GenerationType.IDENTITY)
            private Long id;

            @Column(name = "full_name", nullable = false, length = 100)
            private String fullName;

            @ManyToOne
            @JoinColumn(name = "parent_id", nullable = false,
                        foreignKey = @ForeignKey(name = "fk_parent"))
            private MyEntity parent;

            private static final long serialVersionUID = 1L;
            private byte[] data;

            public String getFullName() { return fullName; }
        }
        '''
        parser = SourceParser(text, kotlin=False, source="MyEntity.java")
        types = parser.parse_java()
        self.assertEqual(len(types), 1)
        entity = types[0]
        self.assertEqual(entity.name, "MyEntity")
        self.assertEqual(entity.supertypes, ["BaseEntity"])
        self.assertEqual(
            [field.name for field in entity.fields],
            ["id", "fullName", "parent", "serialVersionUID", "data"],
        )
        self.assertEqual(entity.fields[4].type, "byte[]")
        self.assertEqual(entity.fields[1].annotations[0].get("length"), 100)
        join = entity.fields[2].annotations[1]
        self.assertEqual(join.get("name"), "parent_id")
        foreign_key = join.get("foreignKey")
        self.assertEqual(foreign_key.get("name"), "fk_parent")

    def test_methods_and_arrays(self):
        text = '''
        class Foo {
            public int[] numbers() { return new int[0]; }
            private String[] names;
            int a, b;
        }
        '''
        entity = SourceParser(text, kotlin=False).parse_java()[0]
        self.assertEqual(entity.fields[0].name, "names")
        self.assertEqual(entity.fields[0].type, "String[]")
        self.assertEqual([f.name for f in entity.fields], ["names", "a", "b"])
        self.assertEqual(entity.methods[0].name, "numbers")


class KotlinParserTests(unittest.TestCase):
    def test_primary_constructor_inference_and_use_site(self):
        text = '''
        package example
        import jakarta.persistence.*
        import java.time.LocalDate

        @Entity
        @Table(name = "things")
        data class Thing(
            @get:Id
            @GeneratedValue(strategy = GenerationType.SEQUENCE)
            val id: Long = 0,
            group_id: Long,
            label: String? = null,
            val whenCreated: LocalDate = LocalDate.now()
        ) {
            var groupId = group_id
            var count = 0
            var ratio = 0.5
            var enabled = true
            var description = "hello"

            @Column(name = "extra", length = 12)
            var extra: String? = null
        }
        '''
        entity = SourceParser(text, kotlin=True, source="Thing.kt").parse_kotlin()[0]
        fields = {field.name: field for field in entity.fields}
        self.assertEqual(fields["id"].annotations[0].simple_name, "Id")
        self.assertEqual(fields["id"].annotations[0].use_site, "get")
        self.assertEqual(fields["groupId"].type, "Long")
        self.assertEqual(fields["count"].type, "Int")
        self.assertEqual(fields["ratio"].type, "Double")
        self.assertEqual(fields["enabled"].type, "Boolean")
        self.assertEqual(fields["description"].type, "String")
        self.assertEqual(fields["whenCreated"].type, "LocalDate")

    def test_body_on_next_line(self):
        text = '''
        @Entity
        class Foo
        {
            @Id
            var id: Long = 0
        }
        '''
        entity = SourceParser(text, kotlin=True, source="Foo.kt").parse_kotlin()[0]
        self.assertEqual([field.name for field in entity.fields], ["id"])

    def test_no_body_class(self):
        text = '''
        class Marker
        @Entity
        class Foo { @Id var id: Long = 0 }
        '''
        types = SourceParser(text, kotlin=True, source="Foo.kt").parse_kotlin()
        self.assertEqual([type_.name for type_ in types], ["Marker", "Foo"])

    def test_enum_class_is_classified_as_enum(self):
        text = '''
        enum class Status { ACTIVE, INACTIVE }

        @Entity
        class Ticket(
            @Id val id: Long = 0,
            @Enumerated(EnumType.STRING) val status: Status = Status.ACTIVE
        )
        '''
        types = SourceParser(text, kotlin=True, source="Ticket.kt").parse_kotlin()
        self.assertEqual(
            [(type_.name, type_.kind) for type_ in types],
            [("Status", "enum"), ("Ticket", "class")],
        )
        ticket = types[1]
        self.assertEqual(
            [(field.name, field.type) for field in ticket.fields],
            [("id", "Long"), ("status", "Status")],
        )

    def test_kotlin_parameter_name_and_type_order(self):
        text = '''
        class Example {
            fun find(
                id: Long,
                label: String? = null,
                values: List<String>
            ): Int = 1
        }
        '''
        entity = SourceParser(text, kotlin=True, source="Example.kt").parse_kotlin()[0]
        parameters = entity.methods[0].parameters
        self.assertEqual(
            [(parameter.name, parameter.type) for parameter in parameters],
            [("id", "Long"), ("label", "String?"), ("values", "List<String>")],
        )


class RegressionParserTests(unittest.TestCase):
    def test_companion_object_is_skipped_without_leaking_fields(self):
        text = """
        @Entity
        class User(
            @Id val id: Long = 0
        ) {
            companion object {
                const val TABLE = "users"
                val leaked: String = "no"
            }
            var after: Int = 0
        }
        """
        entity = SourceParser(text, kotlin=True).parse_kotlin()[0]
        self.assertEqual([field.name for field in entity.fields], ["id", "after"])
        self.assertEqual(entity.inner, [])

    def test_kotlin_less_than_operator_does_not_swallow_following_property(self):
        text = """
        class Example {
            val a = 1 < 2
            val b = 3
        }
        """
        entity = SourceParser(text, kotlin=True).parse_kotlin()[0]
        self.assertEqual([field.name for field in entity.fields], ["a", "b"])

    def test_generic_supertypes_and_protected_constructor(self):
        text = """
        class User protected constructor(
            @field:[Id Column(name = "user_id")] val id: Long = 0
        ) : Base<User>, Other()
        """
        entity = SourceParser(text, kotlin=True).parse_kotlin()[0]
        self.assertEqual(entity.supertypes, ["Base", "Other"])
        self.assertEqual(entity.fields[0].annotations[0].simple_name, "Id")
        self.assertEqual(entity.fields[0].annotations[0].use_site, "field")
        self.assertEqual(entity.fields[0].annotations[1].get("name"), "user_id")

    def test_vararg_attribute_overrides(self):
        text = """
        @AttributeOverrides(
            AttributeOverride(name = "a", column = @Column(name = "A")),
            AttributeOverride(name = "b", column = @Column(name = "B"))
        )
        class X {}
        """
        annotation = SourceParser(text, kotlin=False).parse_java()[0].annotations[0]
        overrides = annotation.get("value")
        self.assertEqual([item.get("name") for item in overrides], ["a", "b"])

    def test_record_components_non_sealed_and_multi_declarators(self):
        text = """
        public sealed class Outer permits Child {
            record Point(int x, @Column(name = "y") int y) {}
            private int a = 1, b = 2;
            non-sealed class Child extends Outer {}
        }
        """
        outer = SourceParser(text, kotlin=False).parse_java()[0]
        self.assertEqual([field.name for field in outer.fields], ["a", "b"])
        point = next(item for item in outer.inner if item.name == "Point")
        self.assertEqual([field.name for field in point.fields], ["x", "y"])
        self.assertEqual(point.fields[1].annotations[0].get("name"), "y")
        self.assertIn("non-sealed", outer.inner[1].modifiers)

    def test_string_concat_array_of_and_unicode_escapes(self):
        text = '''
        @Foo(value = "a" + "b", names = arrayOf<String>("x", "y"), u = "\\u0041")
        class X {}
        '''
        annotation = SourceParser(text, kotlin=False).parse_java()[0].annotations[0]
        self.assertEqual(annotation.get("value"), "ab")
        self.assertEqual(annotation.get("names"), ["x", "y"])
        self.assertEqual(annotation.get("u"), "A")

    def test_package_and_outer_qualified_names(self):
        text = """
        package com.example;
        class Outer {
            class Inner {}
        }
        """
        outer = SourceParser(text, kotlin=False).parse_java()[0]
        self.assertEqual(outer.qualified_name, "com.example.Outer")
        self.assertEqual(outer.inner[0].qualified_name, "com.example.Outer.Inner")

    def test_truncated_kotlin_constructor_does_not_loop_forever(self):
        entity = SourceParser("class X(val a: Int", kotlin=True).parse_kotlin()
        self.assertEqual(len(entity), 1)


class RenderTests(unittest.TestCase):
    def test_render_generics_and_arrays(self):
        tokens = tokenize("List < String > value ;", kotlin=False)
        self.assertEqual(render_tokens(tokens[:-2]), "List<String> value")


if __name__ == "__main__":
    unittest.main()
