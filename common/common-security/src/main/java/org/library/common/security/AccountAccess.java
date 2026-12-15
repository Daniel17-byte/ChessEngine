package org.library.common.security;

import jakarta.servlet.http.HttpServletRequest;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpHeaders;
import org.springframework.http.client.SimpleClientHttpRequestFactory;
import org.springframework.web.client.HttpClientErrorException;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.web.util.WebUtils;

import static org.springframework.http.HttpStatus.*;

/** Ask the issuer for the current identity. No shared signing key or client-supplied roles. */
public class AccountAccess {
    private final RestClient users;
    private final HttpServletRequest request;

    public AccountAccess(@Value("${USERS_SERVICE_BASE_URL:http://127.0.0.1:8081}") String base,
                         HttpServletRequest request) {
        this.request = request;
        var factory = new SimpleClientHttpRequestFactory();
        factory.setConnectTimeout(2000);
        factory.setReadTimeout(3000);
        users = RestClient.builder().baseUrl(base).requestFactory(factory).build();
    }

    public record Identity(String uuid, String username, String role) {}

    public Identity current() {
        if (!"GET".equals(request.getMethod()) && !"1".equals(request.getHeader("X-Chess-Request")))
            throw new ResponseStatusException(FORBIDDEN);
        var cookie = WebUtils.getCookie(request, "chess_access");
        if (cookie == null || !cookie.getValue().matches("[a-zA-Z0-9._-]{1,2048}"))
            throw new ResponseStatusException(UNAUTHORIZED);
        try {
            var identity = users.get().uri("/api/users/me")
                    .header(HttpHeaders.COOKIE, "chess_access=" + cookie.getValue())
                    .header(ApiHeadersFilter.REQUEST_ID, String.valueOf(request.getAttribute(ApiHeadersFilter.REQUEST_ID)))
                    .retrieve().body(Identity.class);
            if (identity == null || identity.uuid() == null) throw new ResponseStatusException(UNAUTHORIZED);
            return identity;
        } catch (HttpClientErrorException.Unauthorized ex) {
            throw new ResponseStatusException(UNAUTHORIZED);
        } catch (RestClientException ex) {
            throw new ResponseStatusException(SERVICE_UNAVAILABLE);
        }
    }

    public void requireStatsOwner(String username) {
        var actor = current();
        if (!username.equals(actor.username()) && !"ADMIN".equals(actor.role()))
            throw new ResponseStatusException(FORBIDDEN);
    }

    public String playerName(String id) {
        if (id == null || id.isBlank()) throw new ResponseStatusException(BAD_REQUEST);
        if (id.matches("guest-(?:[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})"))
            return "Guest " + id.substring(id.length() - 6);
        var actor = current();
        if (!id.equals(actor.uuid())) throw new ResponseStatusException(FORBIDDEN);
        return actor.username();
    }
}
