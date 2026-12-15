# spring-client-generator

Generate Spring request services in Kotlin from an OpenAPI 3.0 / 3.1
specification.

From one OpenAPI document the tool writes:

- **models**: Jackson-ready Kotlin `data class`es, `enum class`es, `sealed
  interface`s for polymorphism and `typealias`es;
- **request services**: one per tag. Each is either a class that calls Spring's
  `RestClient` or an `@HttpExchange` interface;
- **a Spring `@Configuration`** that registers a `RestClient` with a
  configurable base URL, plus every service, as beans.

```text
src/main/kotlin/com/example/petstore/client/
├── PetstoreClientConfiguration.kt
├── api/
│   ├── ApiSupport.kt
│   ├── PetsClient.kt
│   └── StoreClient.kt
└── model/
    ├── Pet.kt   (sealed interface; Cat and Dog implement it)
    ├── Cat.kt
    ├── PetStatus.kt
    └── ...
```

The generated code compiles without warnings and is tested against both
Spring Boot 3.5 (Spring Framework 6.2, Jackson 2) and Spring Boot 4 (Spring
Framework 7, Jackson 3). See [verification](docs/verification.md).

## Quick start

```bash
nix run ./tools/spring-client-generator -- init --input openapi.yaml   # writes springclientgen.toml
$EDITOR springclientgen.toml                                           # set output directory and package
nix run ./tools/spring-client-generator -- generate
```

Without Nix (Python 3.11+):

```bash
pip install ./tools/spring-client-generator     # or: pipx install ...
springclientgen init
springclientgen generate
```

Using the generated services from Spring Boot:

```kotlin
@SpringBootApplication
@Import(PetstoreClientConfiguration::class)
class App

@Service
class Adoption(private val pets: PetsClient) {
    fun available(): List<Pet> = pets.listPets(status = listOf(PetStatus.AVAILABLE))
}
```

```properties
petstore.base-url=https://petstore.example.com/v1
```

## What gets generated

### Request services (`style = "rest-client"`, the default)

```kotlin
class PetsClient(private val restClient: RestClient) {
    /**
     * List all pets
     *
     * `GET /pets`
     *
     * @param limit How many items to return at one time (max 100).
     */
    fun listPets(
        limit: Int? = null,
        status: List<PetStatus>? = null,
        xRequestID: UUID? = null,
    ): List<Pet> {
        return restClient.get()
            .uri { uriBuilder ->
                val uriVariables = mutableMapOf<String, Any?>()
                uriBuilder.path("/pets")
                uriBuilder.addQueryParam(uriVariables, "limit", limit)
                uriBuilder.addQueryParam(uriVariables, "status", status)
                uriBuilder.build(uriVariables)
            }
            .headers { httpHeaders ->
                httpHeaders.addHeader("X-Request-ID", xRequestID)
            }
            .accept(MediaType.APPLICATION_JSON)
            .retrieve()
            .body<List<Pet>>()
            ?: throw IllegalStateException("Empty response body for GET /pets")
    }
}
```

- Required parameters come first. Optional ones are nullable with a `= null`
  default and are left out of the request when null.
- Path and query values go through URI variables, so they are fully
  percent-encoded. That includes `+`, `&` and `=`, which Spring's literal
  query values leave alone.
- Query parameters support the `form` (exploded or comma-joined),
  `spaceDelimited`, `pipeDelimited` and `deepObject` styles. `deepObject`
  flattens maps, lists and generated data classes to `filter[born_after]=…`
  and `ids[0]=…`.
- Header and cookie parameters are supported.
- Request bodies can be JSON (including `+json` types such as
  `application/merge-patch+json`), `application/x-www-form-urlencoded`
  (including `deepObject` fields), `multipart/form-data` (binary parts are
  `org.springframework.core.io.Resource`, other parts can have their own
  content type), `text/*` or binary.
- The response is the first `2XX` that has a body, falling back to `default`.
  If another success code has no body, the return type is nullable. An
  operation without a response body returns `Unit`. With
  `response_entity = true` it returns `ResponseEntity<T>`.
- Error statuses throw Spring's usual `RestClientResponseException`
  subclasses.

### HTTP interfaces (`style = "http-interface"`)

```kotlin
@HttpExchange
interface PetsApi {
    @GetExchange(url = "/pets", accept = ["application/json"])
    fun listPets(
        @RequestParam(name = "limit", required = false) limit: Int? = null,
        @RequestParam(name = "status", required = false) status: List<PetStatus>? = null,
        @RequestHeader(name = "X-Request-ID", required = false) xRequestID: UUID? = null,
    ): List<Pet>
}
```

The generated configuration builds them with `HttpServiceProxyFactory`. Its
conversion service writes parameters with `toString()`, so enums use their
OpenAPI value and dates are ISO-8601. Two OpenAPI features have no
`@HttpExchange` equivalent: `deepObject` parameters and comma-joined
(`explode: false`) arrays. The generator warns when it meets them; use the
`rest-client` style for those APIs.

### Models

| OpenAPI | Kotlin |
| ------- | ------ |
| `object` with `properties` | `data class` (`@JsonInclude(NON_NULL)` unless `include_nulls = true`) |
| `enum` (string, integer, number) | `enum class` with `@JsonValue`/`@JsonCreator`; `toString()` returns the wire value; `x-enum-varnames` is honoured |
| `allOf` | `data class` with every property merged |
| `discriminator` and `allOf` subtypes | `sealed interface` with the shared properties; subtypes `override` them and default the discriminator value |
| `oneOf`/`anyOf` of object `$ref`s | `sealed interface` with `@JsonSubTypes`, by discriminator (`mapping` honoured) or Jackson `DEDUCTION` |
| `oneOf: [X, {type: null}]`, `nullable: true`, `type: [T, "null"]` | `X?` |
| `additionalProperties` | `Map<String, T>` |
| `array` / `uniqueItems` | `List<T>` / `Set<T>` |
| other component schemas | `typealias` |
| `date`, `date-time`, `uuid`, `uri`, `duration`, `byte`, `binary` | `LocalDate`, `OffsetDateTime`, `UUID`, `URI`, `Duration`, `ByteArray` |
| `integer` / `int64` / `number` / `float` / `double` | `Int` / `Long` / `BigDecimal` / `Float` / `Double` |
| anything else, or a mixed `oneOf` | `Any` |

Inline objects and enums get names from where they appear, for example
`PetStatus` for `Pet.status`, `CreatePetRequest` for a request body or
`ListPetsFilter` for a parameter. Properties whose Kotlin name differs from
the JSON name get `@JsonProperty`. Kotlin keywords are escaped, and a property
named `class` becomes `clazz`. Descriptions become KDoc, and `deprecated`
becomes `@Deprecated`.

`$ref` works within the document and across relative files
(`./schemas/order.yaml#/Order`). Remote (`http`) references are rejected.

### Runtime requirements

These are the dependencies a Spring Boot web or `RestClient` project already
has:

- `org.springframework:spring-web` 6.1+ (for `RestClient`) and
  `spring-context` for the configuration;
- Jackson with the Kotlin module: `com.fasterxml.jackson.module:jackson-module-kotlin`
  (Boot 3) or `tools.jackson.module:jackson-module-kotlin` (Boot 4). Models
  only use `com.fasterxml.jackson.annotation`, which both Jackson 2 and 3
  share;
- `kotlin-reflect`, but only when the API uses `deepObject`.

## Configuration

`springclientgen init` writes a commented `springclientgen.toml`. Paths are
relative to that file.

```toml
input = "openapi.yaml"                 # OpenAPI 3.0/3.1, YAML or JSON

[output]
directory = "src/main/kotlin"          # source root; package folders are created inside
package = "com.example.petstore.client"
# model_package = "<package>.model"
# api_package = "<package>.api"
clean = true                           # delete generated files that are no longer produced

[generator]
style = "rest-client"                  # or "http-interface"
# name = "Petstore"                    # configuration class / bean prefix (default: info.title)
# service_suffix = "Client"            # default "Client" or "Api" depending on style
group_by = "tag"                       # or "single": one service for the whole API
# include_tags = ["pets"]
# exclude_tags = ["internal"]
response_entity = false                # return ResponseEntity<T>
configuration = true                   # generate the @Configuration
# base_url_property = "petstore.base-url"   # default "<kebab-name>.base-url"
include_nulls = false                  # serialize null properties

[type_mappings]                        # "type" or "type:format" -> class
"string:date-time" = "java.time.Instant"

[schema_mappings]                      # component -> existing class (no model generated)
Money = "com.example.shared.Money"
```

Command line flags override the file. Without a file, the minimum is:

```bash
springclientgen generate -i openapi.yaml -o src/main/kotlin -p com.example.client
```

| Command | Purpose |
| ------- | ------- |
| `springclientgen generate` | write the sources |
| `springclientgen generate --check` | write nothing; exit 1 when the sources are stale (for CI) |
| `springclientgen generate --dry-run` | print the changes and new file contents |
| `springclientgen init` | write a starter configuration |

Exit codes: `0` success, `1` out of date (`--check`), `2` error. Warnings
about unsupported constructs go to stderr.

### Keeping hand-written code safe

Every generated file starts with
`// Generated by spring-client-generator from <spec>. Do not edit.`. The tool
refuses to overwrite a file without that marker. With `clean = true` it only
deletes marked files, and only in its own packages.

## Generating as part of a Gradle build

The tool is a CLI, so wire it in as an `Exec` task, or commit the output and
run `springclientgen generate --check` in CI:

```kotlin
val generateClient by tasks.registering(Exec::class) {
    commandLine("springclientgen", "-c", "springclientgen.toml", "generate", "-q")
    inputs.files("springclientgen.toml", "openapi.yaml")
    outputs.dir("build/generated/springclientgen/src/main/kotlin")
}
kotlin.sourceSets.main { kotlin.srcDir(generateClient.map { "build/generated/springclientgen/src/main/kotlin" }) }
```

## Limitations

- Swagger 2.0 is not supported; convert it to OpenAPI 3 first.
- Authentication is not generated. Configure it on the `RestClient`, for
  example with a `RestClientCustomizer` or a `ClientHttpRequestInterceptor`
  bean. The generated configuration starts from Spring Boot's
  `RestClient.Builder` when one is available.
- `oneOf`/`anyOf` mixing primitives with objects becomes `Any`, and
  `oneOf`/`anyOf` next to `properties` only generates the shared properties.
  The generator warns about both.
- In form bodies, nested objects are sent with `toString()` unless the field
  declares `style: deepObject` in its `encoding`.
- Multipart files must be `Resource`s that have a filename (for example a
  `FileSystemResource`) for servers to treat them as file uploads.

## Example

[`examples/petstore`](examples/petstore) is a small Gradle project. Its
specification exercises most features: polymorphism, external refs, form,
multipart, binary, deepObject, cookies and keywords. It contains the
generated sources for both styles, plus tests that run them against a mocked
server:

```bash
nix develop ./tools/spring-client-generator
cd tools/spring-client-generator/examples/petstore
springclientgen generate && springclientgen -c springclientgen-http.toml generate
gradle test                                                  # Spring Boot 4 / Kotlin 2.4
gradle test -PspringBootVersion=3.5.16 -PkotlinVersion=2.2.21
```

## Development

```bash
nix develop ./tools/spring-client-generator        # Python, PyYAML, Gradle and a JDK
python -m unittest discover -s tests -t . -v        # unit tests
nix flake check ./tools/spring-client-generator     # package build + unit tests
```

The code is a small pipeline:

1. `loader.py` reads YAML/JSON and resolves `$ref`s across files.
2. `schemas.py` turns schemas into Kotlin types and models, including
   polymorphism.
3. `operations.py` turns paths into service operations.
4. `render.py` writes Kotlin and manages imports.
5. `generate.py` plans the creates, updates and deletes.

## License

GPL-3.0-only, like the rest of this repository.
