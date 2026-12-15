package org.library.usersbe.controller;

import jakarta.servlet.http.HttpServletResponse;
import org.library.usersbe.model.*;
import org.library.usersbe.service.SessionManager;
import org.library.usersbe.service.UserService;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.security.core.Authentication;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;

import java.util.List;
import java.util.UUID;
import static org.springframework.http.HttpStatus.*;

@RestController
@RequestMapping("/api/users")
public class UserController {
    private final UserService users;
    private final SessionManager sessions;

    public UserController(UserService users, SessionManager sessions) {
        this.users = users;
        this.sessions = sessions;
    }

    public record AccountInput(String username, String password, String email,
                               String firstName, String lastName, String phone, UUID uuid) {}
    public record Profile(UUID uuid, String username, String email, String firstName,
                          String lastName, String phone, String role) {
        static Profile of(User user) {
            if (user == null) throw new ResponseStatusException(NOT_FOUND);
            return new Profile(user.getUuid(), user.getUsername(), user.getEmail(), user.getFirstName(),
                    user.getLastName(), user.getPhone(), user.getRole() == null ? "USER" : user.getRole().apiName());
        }
    }

    private void checkOwner(Authentication actor, UUID target) {
        if (!actor.getPrincipal().equals(target) && actor.getAuthorities().stream()
                .noneMatch(a -> a.getAuthority().equals("ROLE_ADMIN"))) throw new ResponseStatusException(FORBIDDEN);
    }

    private void apply(User user, AccountInput input) {
        if (input.username() == null || !input.username().matches("[\\p{L}\\p{N}_.-]{1,64}")
                || input.username().startsWith("guest-") || input.password() == null
                || input.password().length() < 8 || input.password().length() > 256
                || input.email() != null && input.email().length() > 254) throw new ResponseStatusException(BAD_REQUEST);
        user.setUsername(input.username());
        user.setPassword(input.password());
        user.setEmail(input.email());
        user.setFirstName(input.firstName());
        user.setLastName(input.lastName());
        user.setPhone(input.phone());
    }

    @GetMapping
    public List<Profile> all() { return users.getAllUsers().stream().map(Profile::of).toList(); }

    @GetMapping("/me")
    public Profile me(Authentication actor) { return Profile.of(users.getUserByUUID((UUID) actor.getPrincipal())); }

    @GetMapping("/{uuid}")
    public Profile find(@PathVariable UUID uuid, Authentication actor) {
        checkOwner(actor, uuid);
        return Profile.of(users.getUserByUUID(uuid));
    }

    @GetMapping("/username/{username}")
    public Profile byName(@PathVariable String username, Authentication actor) {
        User user = users.getUserByUsername(username);
        if (user == null) throw new ResponseStatusException(NOT_FOUND);
        checkOwner(actor, user.getUuid());
        return Profile.of(user);
    }

    @PostMapping
    @ResponseStatus(CREATED)
    public Profile register(@RequestBody AccountInput input, HttpServletResponse response) {
        User user = new User();
        apply(user, input);
        user.setRole(Role.CLIENT);
        if (users.getUserByUsername(user.getUsername()) != null) throw new ResponseStatusException(CONFLICT);
        try {
            users.createUser(user);
        } catch (DataIntegrityViolationException ex) {
            throw new ResponseStatusException(CONFLICT);
        }
        sessions.start(user, response);
        return Profile.of(user);
    }

    @PostMapping("/authenticate")
    public Profile login(@RequestBody LoginCredentials input, HttpServletResponse response) {
        if (input.getUsername() == null || input.getPassword() == null || input.getPassword().length() > 1024)
            throw new ResponseStatusException(BAD_REQUEST);
        User user = users.authenticate(input.getUsername(), input.getPassword());
        if (user == null) throw new ResponseStatusException(UNAUTHORIZED);
        sessions.start(user, response);
        return Profile.of(user);
    }

    @PostMapping("/refresh")
    public Profile refresh(@CookieValue(name = SessionManager.REFRESH, required = false) String refresh,
                           HttpServletResponse response) {
        User user = sessions.rotate(refresh, response);
        if (user == null) throw new ResponseStatusException(UNAUTHORIZED);
        return Profile.of(user);
    }

    @PostMapping("/logout")
    @ResponseStatus(NO_CONTENT)
    public void logout(@CookieValue(name = SessionManager.REFRESH, required = false) String refresh,
                       @CookieValue(name = SessionManager.ACCESS, required = false) String access,
                       HttpServletResponse response) {
        sessions.logout(refresh, access, response);
    }

    @Transactional
    @PutMapping("/{uuid}")
    public Profile update(@PathVariable UUID uuid, @RequestBody AccountInput input, Authentication actor) {
        checkOwner(actor, uuid);
        if (input.uuid() != null && !uuid.equals(input.uuid())) throw new ResponseStatusException(BAD_REQUEST);
        User user = users.getUserByUUID(uuid);
        if (user == null) throw new ResponseStatusException(NOT_FOUND);
        // Statistics are keyed by username. Renaming requires a coordinated migration.
        if (!user.getUsername().equals(input.username())) throw new ResponseStatusException(CONFLICT);
        apply(user, input);
        users.updateUser(user);
        sessions.revokeAll(uuid);
        return Profile.of(user);
    }

    @Transactional
    @DeleteMapping("/{uuid}")
    @ResponseStatus(NO_CONTENT)
    public void delete(@PathVariable UUID uuid, Authentication actor) {
        checkOwner(actor, uuid);
        if (users.getUserByUUID(uuid) == null) throw new ResponseStatusException(NOT_FOUND);
        sessions.revokeAll(uuid);
        users.deleteUser(uuid);
    }
}
