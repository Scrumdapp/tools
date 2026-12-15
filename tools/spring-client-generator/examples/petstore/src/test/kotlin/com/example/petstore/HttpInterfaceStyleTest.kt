package com.example.petstore

import com.example.petstore.http.PetstoreHttpClientConfiguration
import com.example.petstore.http.api.PetsApi
import com.example.petstore.http.api.StoreApi
import com.example.petstore.http.model.Cat
import com.example.petstore.http.model.Dog
import com.example.petstore.http.model.NewPet
import com.example.petstore.http.model.NewPetPetType
import com.example.petstore.http.model.OrderStatus
import com.example.petstore.http.model.PetStatus
import com.example.petstore.http.model.PhotoMetadata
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
import org.springframework.test.web.client.response.MockRestResponseCreators.withSuccess
import org.springframework.web.client.RestClient
import java.time.OffsetDateTime
import java.util.UUID
import java.util.function.Supplier
import kotlin.test.AfterTest
import kotlin.test.BeforeTest
import kotlin.test.Test
import kotlin.test.assertContains
import kotlin.test.assertEquals
import kotlin.test.assertIs

/** Drives the @HttpExchange interfaces through the generated configuration. */
class HttpInterfaceStyleTest {
    private val builder = RestClient.builder()
    private val server = MockRestServiceServer.bindTo(builder).build()
    private val context = AnnotationConfigApplicationContext()
    private lateinit var pets: PetsApi
    private lateinit var store: StoreApi

    @BeforeTest
    fun start() {
        context.environment.propertySources.addFirst(MapPropertySource("test", mapOf("petstore.base-url" to BASE)))
        context.registerBean(RestClient.Builder::class.java, Supplier { builder })
        context.register(PetstoreHttpClientConfiguration::class.java)
        context.refresh()
        pets = context.getBean(PetsApi::class.java)
        store = context.getBean(StoreApi::class.java)
    }

    @AfterTest
    fun stop() {
        context.close()
        server.verify()
    }

    @Test
    fun `enums are sent by their wire value`() {
        val requestId = UUID.fromString("7c9e6679-7425-40de-944b-e07fc1f90ae7")
        server.expect(requestTo("$BASE/pets?limit=5&status=available&status=in-review&q=a%2Bb%26c"))
            .andExpect(header("X-Request-ID", requestId.toString()))
            .andRespond(withSuccess(PETS_JSON, MediaType.APPLICATION_JSON))

        val result = pets.listPets(
            limit = 5,
            status = listOf(PetStatus.AVAILABLE, PetStatus.IN_REVIEW),
            q = "a+b&c",
            xRequestID = requestId,
        )
        assertIs<Cat>(result[0])
        assertIs<Dog>(result[1])
    }

    @Test
    fun `json body`() {
        server.expect(requestTo("$BASE/pets"))
            .andExpect(method(HttpMethod.POST))
            .andExpect(content().string("""{"name":"Rex","petType":"dog"}"""))
            .andRespond(
                withSuccess("""{"id": 9, "name": "Rex", "petType": "dog", "packSize": 1}""", MediaType.APPLICATION_JSON),
            )

        assertIs<Dog>(pets.createPet(NewPet(name = "Rex", petType = NewPetPetType.DOG)))
    }

    @Test
    @Suppress("DEPRECATION")
    fun `cookies and void responses`() {
        server.expect(requestTo("$BASE/pets/42?hard=true"))
            .andExpect(method(HttpMethod.DELETE))
            .andExpect(header("Cookie", "session=abc"))
            .andRespond(withNoContent())

        pets.deletePet(42, hard = true, session = "abc")
    }

    @Test
    fun `multipart upload`() {
        server.expect(requestTo("$BASE/pets/1/photo"))
            .andExpect(content().contentTypeCompatibleWith(MediaType.MULTIPART_FORM_DATA))
            .andExpect(
                RequestMatcher { request ->
                    val body = (request as MockClientHttpRequest).bodyAsString
                    assertContains(body, """name="file"; filename="photo.png"""")
                    assertContains(body, """{"camera":"X100"}""")
                },
            )
            .andRespond(withNoContent())

        val photo = object : ByteArrayResource(byteArrayOf(9, 9)) {
            override fun getFilename() = "photo.png"
        }
        pets.uploadPhoto(1, photo, metadata = PhotoMetadata(camera = "X100"))
    }

    @Test
    fun `form body`() {
        server.expect(requestTo("$BASE/store/orders"))
            .andExpect(content().contentType(MediaType.APPLICATION_FORM_URLENCODED))
            .andExpect(
                content().formDataContains(
                    mapOf("petId" to "7", "quantity" to "2", "shipDate" to "2024-05-01T10:15:30Z"),
                ),
            )
            .andRespond(
                withSuccess(
                    """{"id": "7c9e6679-7425-40de-944b-e07fc1f90ae7", "petId": 7, "quantity": 2, "status": "placed"}""",
                    MediaType.APPLICATION_JSON,
                ),
            )

        val order = store.placeOrder(7, 2, shipDate = OffsetDateTime.parse("2024-05-01T10:15:30Z"))
        assertEquals(OrderStatus.PLACED, order.status)
    }
}
