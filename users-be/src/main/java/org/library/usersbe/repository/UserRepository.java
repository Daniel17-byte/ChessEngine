package org.library.usersbe.repository;

import org.library.usersbe.model.User;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.stereotype.Repository;

import java.util.UUID;

@Repository
public interface UserRepository extends JpaRepository<User, UUID> {
    User getUserByUsername(String username);

    void delete(User user);

    User findByUuid(UUID uuid);

    boolean existsUserByUuid(UUID uuid);
}
