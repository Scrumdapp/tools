# Verification

The tool is verified at three levels.

## 1. Unit tests (Python)

```bash
python -m unittest discover -s tests -t . -v
```

The tests cover naming, `$ref` resolution, schema mapping (nullability,
enums, `allOf`, polymorphism, aliases and mappings), operations (parameters,
bodies, response selection and styles), the Kotlin output of both styles,
the create/update/delete plan and the CLI. `ExampleTests` fails whenever the
committed sources in `examples/petstore` differ from what the generator
produces now.

`nix flake check ./tools/spring-client-generator` runs the same suite inside
the Nix sandbox.

## 2. Behaviour tests (Kotlin, Gradle)

`examples/petstore` compiles the generated sources with
`allWarningsAsErrors` and `-Xjsr305=strict`. It then calls them against
Spring's `MockRestServiceServer`, for both the `RestClient` and the
`@HttpExchange` style, and checks:

- exact request URLs, including the percent-encoding of reserved characters,
  enum wire values, comma-joined arrays and `deepObject` brackets;
- headers, cookies, `Accept` and `Content-Type`;
- JSON bodies (nulls left out), `merge-patch+json`, form bodies (including
  `deepObject` maps) and multipart bodies (file parts and JSON parts);
- polymorphic responses by discriminator (`Cat`/`Dog`) and by deduction
  (`CardPayment`/`BankTransfer`), maps, binary and text responses, empty
  `204` results and 404 errors;
- the generated `@Configuration` in a real Spring application context.

CI runs this suite against two stacks:

| Spring Boot BOM | Spring Framework | Jackson | Kotlin |
| --------------- | ---------------- | ------- | ------ |
| 3.5.16 | 6.2 | 2.19 | 2.2.21 |
| 4.2.0 | 7.1 | 3 | 2.4.21 |

## 3. Real-world specifications

During development, clients for three large public specifications were
generated in both styles. They were then compiled with the same strict
settings (`allWarningsAsErrors`, Spring Boot 4.2 / Kotlin 2.4):

| Specification | Size | Result |
| ------------- | ---- | ------ |
| Swagger Petstore v3 (`petstore3.swagger.io`) | 17 KB JSON | compiles |
| GitHub REST API (`github/rest-api-description`) | 11 MB YAML | compiles |
| Stripe API (`stripe/openapi`) | 6.6 MB YAML | compiles |

Together that is 27,085 generated Kotlin files with 0 errors and 0 warnings.
Several fixes came out of this exercise:

- request bodies on `DELETE`/`GET` use `RestClient.method(...)`;
- the generic `@HttpExchange` is used where `@DeleteExchange`/`@GetExchange`
  has no `contentType`;
- required bodies with a nullable type are handled;
- nullability is kept on references rather than on aliases;
- `deepObject` is supported for Stripe-style APIs;
- the YAML loader uses libyaml's C parser, which cut the parse time of the
  GitHub specification from about 20 s to 5 s.

To repeat this step, download a specification, generate into a copy of the
example's Gradle project, and run `gradle compileKotlin`.
