package com.example.domain;

import jakarta.persistence.*;
import java.math.BigDecimal;
import java.time.LocalDate;
import java.util.Date;
import java.util.List;

@Entity
@Table(
    name = "users",
    uniqueConstraints = {
        @UniqueConstraint(name = "uk_users_email_tenant", columnNames = {"email", "tenant_id"})
    },
    indexes = {
        @Index(name = "idx_users_display_name", columnList = "display_name"),
        @Index(name = "idx_users_email", columnList = "email", unique = true)
    }
)
public class User extends BaseEntity {

    @Column(name = "email", nullable = false, length = 320)
    private String email;

    @Column(name = "display_name", length = 100)
    private String displayName;

    @Column(name = "tenant_id", nullable = false)
    private Long tenantId;

    @Column(name = "balance", precision = 19, scale = 4)
    private BigDecimal balance;

    @Column(name = "birthday")
    private LocalDate birthday;

    @Temporal(TemporalType.DATE)
    @Column(name = "legacy_date")
    private Date legacyDate;

    @Enumerated(EnumType.STRING)
    @Column(name = "status", nullable = false, length = 20)
    private UserStatus status;

    @Lob
    @Column(name = "avatar")
    private byte[] avatar;

    @Column(name = "settings", columnDefinition = "jsonb default '{}'::jsonb")
    private String settings;

    @Embedded
    private Address address;

    @OneToMany(mappedBy = "user")
    private List<Order> orders;

    @Transient
    private String cacheKey;

    public String getEmail() {
        return email;
    }
}
