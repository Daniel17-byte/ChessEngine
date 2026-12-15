package org.library.usersbe.repository;

import jakarta.persistence.LockModeType;
import org.library.usersbe.model.LoginSession;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Lock;

import java.time.Instant;
import java.util.Optional;
import java.util.UUID;

public interface LoginSessions extends JpaRepository<LoginSession, UUID> {
    @Lock(LockModeType.PESSIMISTIC_WRITE)
    Optional<LoginSession> findLockedById(UUID id);
    void deleteByAccountId(UUID accountId);
    void deleteByExpiresBefore(Instant now);
}
