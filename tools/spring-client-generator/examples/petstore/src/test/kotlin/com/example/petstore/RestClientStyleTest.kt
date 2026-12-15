package com.example.petstore

import com.example.petstore.client.PetstoreClientConfiguration
import com.example.petstore.client.api.DefaultClient
import com.example.petstore.client.api.PetsClient
import com.example.petstore.client.api.StoreClient
import com.example.petstore.client.model.BankTransfer
import com.example.petstore.client.model.CardPayment
import com.example.petstore.client.model.Cat
import com.example.petstore.client.model.CatHuntingSkill
import com.example.petstore.client.model.Dog
import com.example.petstore.client.model.ListPetsFilter
import com.example.petstore.client.model.NewPet
import com.example.petstore.client.model.NewPetPetType
import com.example.petstore.client.model.OrderStatus
import com.example.petstore.client.model.PetStatus
import com.example.petstore.client.model.PhotoMetadata
import com.example.petstore.client.model.UpdatePetRequest
import org.springframework.context.annotation.AnnotationConfigApplicationContext
import org.springframework.core.env.MapPropertySource
import org.springframework.core.io.ByteArrayResource
import org.springframework.http.HttpMethod
import org.springframework.http.MediaType
import org.springframework.mock.http.client.MockClientHttpRequest
import org.springframework.test.web.client.MockRestServiceServer
import org.springframework.test.web.client.RequestMatcher
import org.springframework.test.web.client.match.MockRestRequestMatchers.content
import org.springframework.test.web.client.match.MockRestRequestMatchers.header
import org.springframework.test.web.client.match.MockRestRequestMatchers.method
import org.springframework.test.web.client.match.MockRestRequestMatchers.requestTo
import org.springframework.test.web.client.response.MockRestResponseCreators.withNoContent
import org.springframework.test.web.client.response.MockRestResponseCreators.withResourceNotFound
import org.springframework.test.web.client.response.MockRestResponseCreators.withSuccess
import org.springframework.web.client.HttpClientErrorException
import org.springframework.web.client.RestClient
import java.math.BigDecimal
import java.time.LocalDate
import java.time.OffsetDateTime
import java.util.UUID
import java.util.function.Supplier
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertContains
import kotlin.test.assertContentEquals
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertIs
import kotlin.test.assertNull
import kotlin.test.assertTrue

const val BASE = "https://petstore.example.com/v1"

const val PETS_JSON = """
[
  {"id": 1, "name": "Tom", "petType": "cat", "status": "in-review", "born_at": "2020-02-29",
   "class": "Mammalia", "indoor": true, "huntingSkill": "lazy", "attributes": {"color": "grey"}},
  {"id": 2, "name": "Rex", "petType": "dog", "packSize": 3, "in": "yard", "tags": null}
]
"""

class RestClientStyleTest {
    private val builder = RestClient.builder().baseUrl(BASE)
    private val server = MockRestServiceServer.bindTo(builder).build()
    private val restClient = builder.build()
    private val pets = PetsClient(restClient)
    private val store = StoreClient(restClient)

    @AfterTest
    fun verify() = server.verify()

    @Test
    fun `query parameters, headers and polymorphic responses`() {
        val requestId = UUID.fromString("7c9e6679-7425-40de-944b-e07fc1f90ae7")
        server.expect(
            requestTo(
                "$BASE/pets?limit=5&status=available&status=in-review&tags=a%2Cb&q=a%2Bb%26c%3Dd%20%C3%A9" +
                    "&filter%5Bborn_after%5D=2020-01-01&filter%5Bnames%5D%5B0%5D=Tom&filter%5Bnames%5D%5B1%5D=Rex",
            ),
        )
            .andExpect(method(HttpMethod.GET))
            .andExpect(header("X-Request-ID", requestId.toString()))
            .andExpect(header("Accept", "application/json"))
            .andRespond(withSuccess(PETS_JSON, MediaType.APPLICATION_JSON))

        val result = pets.listPets(
            limit = 5,
            status = listOf(PetStatus.AVAILABLE, PetStatus.IN_REVIEW),
            tags = listOf("a", "b"),
            q = "a+b&c=d é",
            filter = ListPetsFilter(bornAfter = LocalDate.of(2020, 1, 1), names = listOf("Tom", "Rex")),
            xRequestID = requestId,
        )

        val cat = assertIs<Cat>(result[0])
        assertEquals(PetStatus.IN_REVIEW, cat.status)
        assertEquals(LocalDate.of(2020, 2, 29), cat.bornAt)
        assertEquals("Mammalia", cat.clazz)
        assertEquals(CatHuntingSkill.LAZY, cat.huntingSkill)
        assertEquals(mapOf("color" to "grey"), cat.attributes)
        val dog = assertIs<Dog>(result[1])
        assertEquals(3, dog.packSize)
        assertEquals("yard", dog.`in`)
        assertNull(dog.tags)
    }

    @Test
    fun `optional parameters are left out`() {
        server.expect(requestTo("$BASE/pets"))
            .andExpect { request -> assertTrue(request.headers["X-Request-ID"] == null) }
            .andRespond(withSuccess("[]", MediaType.APPLICATION_JSON))

        assertEquals(emptyList(), pets.listPets())
    }

    @Test
    fun `json request body omits nulls`() {
        server.expect(requestTo("$BASE/pets"))
            .andExpect(method(HttpMethod.POST))
            .andExpect(content().contentType(MediaType.APPLICATION_JSON))
            .andExpect(content().string("""{"name":"Rex","petType":"dog"}"""))
            .andRespond(
                withSuccess(
                    """{"id": 9, "name": "Rex", "petType": "dog", "packSize": 1}""",
                    MediaType.APPLICATION_JSON,
                ),
            )

        val created = pets.createPet(NewPet(name = "Rex", petType = NewPetPetType.DOG))
        assertEquals(9L, assertIs<Dog>(created).id)
    }

    @Test
    fun `path variables are encoded`() {
        server.expect(requestTo("$BASE/pets/42"))
            .andRespond(withSuccess("""{"id": 42, "name": "Tom", "petType": "cat"}""", MediaType.APPLICATION_JSON))

        assertEquals("Tom", pets.getPet(42).name)
    }

    @Test
    @Suppress("DEPRECATION")
    fun `cookies and bodiless responses`() {
        server.expect(requestTo("$BASE/pets/42?hard=true"))
            .andExpect(method(HttpMethod.DELETE))
            .andExpect(header("Cookie", "session=abc"))
            .andRespond(withNoContent())

        pets.deletePet(42, hard = true, session = "abc")
    }

    @Test
    fun `optional body with custom content type and empty success`() {
        server.expect(requestTo("$BASE/pets/1"))
            .andExpect(method(HttpMethod.PATCH))
            .andExpect(content().contentType("application/merge-patch+json"))
            .andExpect(content().string("""{"status":"sold"}"""))
            .andRespond(withNoContent())

        assertNull(pets.updatePet(1, UpdatePetRequest(status = PetStatus.SOLD)))
    }

    @Test
    fun `binary download`() {
        server.expect(requestTo("$BASE/pets/1/photo"))
            .andExpect(header("Accept", "image/png"))
            .andRespond(withSuccess(byteArrayOf(1, 2, 3), MediaType.IMAGE_PNG))

        assertContentEquals(byteArrayOf(1, 2, 3), pets.downloadPhoto(1))
    }

    @Test
    fun `multipart upload`() {
        server.expect(requestTo("$BASE/pets/1/photo"))
            .andExpect(method(HttpMethod.PUT))
            .andExpect(content().contentTypeCompatibleWith(MediaType.MULTIPART_FORM_DATA))
            .andExpect(
                RequestMatcher { request ->
                    val body = (request as MockClientHttpRequest).bodyAsString
                    assertContains(body, """name="file"; filename="photo.png"""")
                    assertContains(body, """name="caption"""")
                    assertContains(body, "A good boy")
                    assertContains(body, """{"camera":"X100"}""")
                    assertContains(body, "Content-Type: application/json")
                },
            )
            .andRespond(withNoContent())

        val photo = object : ByteArrayResource(byteArrayOf(9, 9)) {
            override fun getFilename() = "photo.png"
        }
        pets.uploadPhoto(1, photo, caption = "A good boy", metadata = PhotoMetadata(camera = "X100"))
    }

    @Test
    fun `form body and schema from an external file`() {
        server.expect(requestTo("$BASE/store/orders"))
            .andExpect(content().contentType(MediaType.APPLICATION_FORM_URLENCODED))
            .andExpect(
                content().formDataContains(
                    mapOf(
                        "petId" to "7",
                        "quantity" to "2",
                        "shipDate" to "2024-05-01T10:15:30Z",
                        "metadata[source]" to "web",
                    ),
                ),
            )
            .andRespond(
                withSuccess(
                    """{"id": "7c9e6679-7425-40de-944b-e07fc1f90ae7", "petId": 7, "quantity": 2, "status": "approved"}""",
                    MediaType.APPLICATION_JSON,
                ),
            )

        val order = store.placeOrder(
            7,
            2,
            shipDate = OffsetDateTime.parse("2024-05-01T10:15:30Z"),
            metadata = mapOf("source" to "web"),
        )
        assertEquals(OrderStatus.APPROVED, order.status)
    }

    @Test
    fun `maps and deduction based oneOf`() {
        server.expect(requestTo("$BASE/store/inventory"))
            .andRespond(withSuccess("""{"available": 3, "sold": 1}""", MediaType.APPLICATION_JSON))
        server.expect(requestTo("$BASE/store/payments"))
            .andExpect(content().string("""{"cardNumber":"4111","amount":12.5}"""))
            .andRespond(withSuccess("""{"iban": "NL91ABNA0417164300", "amount": 12.5}""", MediaType.APPLICATION_JSON))

        assertEquals(mapOf("available" to 3, "sold" to 1), store.getInventory())
        val payment = store.pay(CardPayment(cardNumber = "4111", amount = BigDecimal("12.5")))
        assertEquals("NL91ABNA0417164300", assertIs<BankTransfer>(payment).iban)
    }

    @Test
    fun `plain text responses and errors`() {
        server.expect(requestTo("$BASE/health"))
            .andRespond(withSuccess("OK", MediaType.TEXT_PLAIN))
        server.expect(requestTo("$BASE/pets/404"))
            .andRespond(withResourceNotFound())

        assertEquals("OK", DefaultClient(restClient).health())
        assertFailsWith<HttpClientErrorException.NotFound> { pets.getPet(404) }
    }

    @Test
    fun `generated configuration wires every client`() {
        val contextBuilder = RestClient.builder()
        val contextServer = MockRestServiceServer.bindTo(contextBuilder).build()
        contextServer.expect(requestTo("http://petstore.test/api/pets/5"))
            .andRespond(withSuccess("""{"id": 5, "name": "Tom", "petType": "cat"}""", MediaType.APPLICATION_JSON))

        AnnotationConfigApplicationContext().use { context ->
            context.environment.propertySources.addFirst(
                MapPropertySource("test", mapOf("petstore.base-url" to "http://petstore.test/api")),
            )
            context.registerBean(RestClient.Builder::class.java, Supplier { contextBuilder })
            context.register(PetstoreClientConfiguration::class.java)
            context.refresh()

            assertEquals(5L, context.getBean(PetsClient::class.java).getPet(5).id)
            context.getBean(StoreClient::class.java)
            context.getBean(DefaultClient::class.java)
        }
        contextServer.verify()
    }
}
