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


class RenderTests(unittest.TestCase):
    def test_render_generics_and_arrays(self):
        tokens = tokenize("List < String > value ;", kotlin=False)
        self.assertEqual(render_tokens(tokens[:-2]), "List<String> value")


if __name__ == "__main__":
    unittest.main()
