package org.library.usersbe.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.http.Cookie;
import org.junit.jupiter.api.Test;
import org.library.usersbe.model.Role;
import org.library.usersbe.repository.LoginSessions;
import org.library.usersbe.repository.UserRepository;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.request.MockHttpServletRequestBuilder;

import java.time.Instant;
import java.util.UUID;
import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

@SpringBootTest
@AutoConfigureMockMvc
class SessionManagerTest {
    @Autowired MockMvc api;
    @Autowired UserRepository users;
    @Autowired LoginSessions sessions;
    @Autowired ObjectMapper mapper;

    private MockHttpServletRequestBuilder write(String path) {
        return post("/api/users" + path).header("X-Chess-Request", "1").contentType("application/json");
    }

    private MockHttpServletResponse register(String username) throws Exception {
        return api.perform(write("").content("""
                {"username":"%s","password":"testing-password","role":"ADMIN","uuid":"00000000-0000-0000-0000-000000000000"}
                """.formatted(username))).andExpect(status().isCreated())
                .andExpect(jsonPath("$.role").value("USER")).andExpect(jsonPath("$.password").doesNotExist())
                .andReturn().getResponse();
    }

    @Test void registrationAndAccess() throws Exception {
        var res = register("alice");
        var cookie = res.getCookie("chess_access");
        assertTrue(cookie.isHttpOnly());
        assertTrue(res.getCookie("chess_refresh").isHttpOnly());
        assertNotEquals(new UUID(0,0), users.getUserByUsername("alice").getUuid());
        api.perform(get("/api/users/me").cookie(cookie)).andExpect(status().isOk())
                .andExpect(jsonPath("$.username").value("alice"));
        api.perform(get("/api/users").cookie(cookie)).andExpect(status().isForbidden());
        api.perform(get("/api/users/me")).andExpect(status().isUnauthorized());
        api.perform(get("/api/users/me").cookie(new Cookie("chess_access", cookie.getValue() + "xxx")))
                .andExpect(status().isUnauthorized());
    }

    @Test void refreshRotatesAndLogoutRevokes() throws Exception {
        var res = register("bob");
        var old = res.getCookie("chess_refresh");
        var next = api.perform(write("/refresh").cookie(old)).andExpect(status().isOk()).andReturn().getResponse();
        var refresh = next.getCookie("chess_refresh");
        assertNotEquals(old.getValue(), refresh.getValue());
        api.perform(write("/refresh").cookie(old)).andExpect(status().isUnauthorized());
        api.perform(write("/logout").cookie(refresh, next.getCookie("chess_access"))).andExpect(status().isNoContent())
                .andExpect(cookie().maxAge("chess_access", 0)).andExpect(cookie().maxAge("chess_refresh", 0));
        api.perform(write("/refresh").cookie(refresh)).andExpect(status().isUnauthorized());
        api.perform(get("/api/users/me").cookie(res.getCookie("chess_access"))).andExpect(status().isUnauthorized());
    }

    @Test void accountIsolation() throws Exception {
        var cookie = register("carol").getCookie("chess_access");
        var other = mapper.readTree(register("dave").getContentAsString()).get("uuid").asText();
        api.perform(get("/api/users/" + other).cookie(cookie)).andExpect(status().isForbidden());
        api.perform(delete("/api/users/" + other).cookie(cookie).header("X-Chess-Request", "1"))
                .andExpect(status().isForbidden());
        api.perform(put("/api/users/" + users.getUserByUsername("carol").getUuid()).cookie(cookie)
                .header("X-Chess-Request", "1").contentType("application/json").content("{\"uuid\":\""+other+"\"}"))
                .andExpect(status().isBadRequest());
    }

    @Test void rolesAreReadFromServer() throws Exception {
        var cookie = register("eve").getCookie("chess_access");
        var user = users.getUserByUsername("eve");
        user.setRole(Role.PREMIUM);
        users.save(user);
        api.perform(get("/api/users/me").cookie(cookie)).andExpect(jsonPath("$.role").value("PREMIUM"));
        api.perform(get("/api/users").cookie(cookie)).andExpect(status().isForbidden());
        user.setRole(Role.ADMIN);
        users.save(user);
        api.perform(get("/api/users").cookie(cookie)).andExpect(status().isOk())
                .andExpect(jsonPath("$[0].password").doesNotExist());
    }

    @Test void expiredSessionDenied() throws Exception {
        var res = register("fred");
        var refresh = res.getCookie("chess_refresh");
        var row = sessions.findById(UUID.fromString(refresh.getValue().substring(0,36))).orElseThrow();
        assertFalse(refresh.getValue().contains(row.digest));
        row.expires = Instant.now().minusSeconds(10);
        sessions.save(row);
        api.perform(write("/refresh").cookie(refresh)).andExpect(status().isUnauthorized());
        api.perform(get("/api/users/me").cookie(res.getCookie("chess_access"))).andExpect(status().isUnauthorized());
    }

    @Test void loginAndCsrf() throws Exception {
        register("grace");
        String body = "{\"username\":\"grace\",\"password\":\"testing-password\"}";
        api.perform(post("/api/users/authenticate").contentType("application/json").content(body))
                .andExpect(status().isForbidden());
        api.perform(write("/authenticate").content(body)).andExpect(status().isOk())
                .andExpect(cookie().exists("chess_access"));
        api.perform(write("/authenticate").content(body.replace("testing", "invalid"))).andExpect(status().isUnauthorized());
        api.perform(write("").content(body)).andExpect(status().isConflict());
    }

    @Test void logoutWithoutSession() throws Exception {
        api.perform(write("/logout")).andExpect(status().isNoContent());
    }
}
