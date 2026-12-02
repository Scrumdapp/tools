package com.example.domain;

import jakarta.persistence.Column;
import jakarta.persistence.Embeddable;

@Embeddable
public class Address {

    @Column(name = "street", length = 200)
    private String street;

    @Column(name = "postal_code", length = 12)
    private String postalCode;

    @Column(name = "country", nullable = false, length = 2)
    private String country;
}
