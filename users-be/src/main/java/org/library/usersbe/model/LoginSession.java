package org.library.usersbe.model;

import jakarta.persistence.*;
import java.time.Instant;
import java.util.UUID;

@Entity
@Table(name = "login_sessions", indexes = @Index(columnList = "accountId"))
public class LoginSession {
    @Id public UUID id;
    @Column(name = "accountId", nullable = false) public UUID accountId;
    @Column(nullable = false, length = 64) public String digest;
    @Column(nullable = false) public Instant expires;
    @Version private Long version;
}
