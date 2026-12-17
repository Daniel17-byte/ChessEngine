package org.library.gatewayapi;

import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.Test;
import org.springframework.mock.web.MockHttpServletRequest;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import static org.junit.jupiter.api.Assertions.*;

class ApiProxyControllerTests {
    @Test
    void postUnauthorizedPreservesBodyWithoutForwardingLengthOrCors() throws Exception {
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        byte[] error = "{\"error\":\"Invalid admin key\"}".getBytes(StandardCharsets.UTF_8);
        server.createContext("/api/admin/session", exchange -> {
            exchange.getRequestBody().readAllBytes();
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.getResponseHeaders().set("Access-Control-Allow-Origin", "http://localhost:3000");
            exchange.sendResponseHeaders(401, error.length);
            exchange.getResponseBody().write(error);
            exchange.close();
        });
        server.start();
        try {
            String base = "http://127.0.0.1:" + server.getAddress().getPort();
            var proxy = new ApiProxyController(new WebConfig().restTemplate(), base, base, base, base, base);
            var request = new MockHttpServletRequest("POST", "/api/admin/session");
            request.addHeader("Content-Type", "application/json");
            var result = proxy.proxyRequest(request, "{\"token\":\"invalid\"}".getBytes(StandardCharsets.UTF_8));
            assertEquals(401, result.getStatusCode().value());
            assertArrayEquals(error, result.getBody());
            assertFalse(result.getHeaders().containsKey("Content-Length"));
            assertFalse(result.getHeaders().containsKey("Access-Control-Allow-Origin"));
        } finally {
            server.stop(0);
        }
    }
    @Test
    void browserOriginIsNotForwardedToInternalUserService() throws Exception {
        var observed = new java.util.concurrent.atomic.AtomicReference<String>();
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/api/users", exchange -> {
            observed.set(exchange.getRequestHeaders().getFirst("Origin"));
            exchange.sendResponseHeaders(200, 2);
            exchange.getResponseBody().write("{}".getBytes(StandardCharsets.UTF_8));
            exchange.close();
        });
        server.start();
        try {
            String base = "http://127.0.0.1:" + server.getAddress().getPort();
            var proxy = new ApiProxyController(new WebConfig().restTemplate(), base, base, base, base, base);
            var request = new MockHttpServletRequest("GET", "/api/users");
            request.addHeader("Origin", "http://192.168.10.20:3000");
            assertEquals(200, proxy.proxyRequest(request, null).getStatusCode().value());
            assertNull(observed.get());
        } finally { server.stop(0); }
    }

    @Test
    void stripsForgedProgressIdentityAndAccountCookies() throws Exception {
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/api/game/progress/state", exchange -> {
            var headers = exchange.getRequestHeaders();
            boolean safe = !headers.containsKey("X-Progress-Identity") &&
                    !headers.containsKey("X_Progress_Identity") && !headers.containsKey("Cookie");
            exchange.sendResponseHeaders(safe ? 200 : 400, -1);
            exchange.close();
        });
        server.start();
        try {
            String base = "http://127.0.0.1:" + server.getAddress().getPort();
            var proxy = new ApiProxyController(new WebConfig().restTemplate(), base, base, base, base, base);
            var request = new MockHttpServletRequest("GET", "/api/game/progress/state");
            request.addHeader("X-Progress-Identity", "forged");
            request.addHeader("X_Progress_Identity", "forged");
            request.addHeader("Cookie", "chess_access=fake; chess_refresh=fake");
            assertEquals(200, proxy.proxyRequest(request, null).getStatusCode().value());
        } finally { server.stop(0); }
    }

    @Test
    void isolatesCredentialsAndRejectsAmbiguousPaths() throws Exception {
        var seen = new java.util.concurrent.atomic.AtomicReference<com.sun.net.httpserver.Headers>();
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", exchange -> {
            seen.set(exchange.getRequestHeaders());
            exchange.sendResponseHeaders(204, -1);
            exchange.close();
        });
        server.start();
        try {
            String base = "http://127.0.0.1:" + server.getAddress().getPort();
            var proxy = new ApiProxyController(new WebConfig().restTemplate(), base, base, base, base, base);
            var expected = java.util.Map.of("/api/admin", "chess_admin=a", "/api/game", "",
                    "/api/users/refresh", "chess_access=b; chess_refresh=c", "/api/stats", "chess_access=b");
            for (var entry : expected.entrySet()) {
                var req = new MockHttpServletRequest("GET", entry.getKey());
                req.setCookies(new jakarta.servlet.http.Cookie("chess_admin", "a"),
                        new jakarta.servlet.http.Cookie("chess_access", "b"),
                        new jakarta.servlet.http.Cookie("chess_refresh", "c"));
                req.addHeader("Authorization", "Bearer untrusted");
                req.addHeader("X-Forwarded-For", "untrusted");
                req.addHeader("X_Progress_Identity", "untrusted");
                proxy.proxyRequest(req, null);
                assertEquals(entry.getValue(), java.util.Objects.toString(seen.get().getFirst("Cookie"), ""));
                for (String name : java.util.List.of("Authorization", "X-Forwarded-For", "X_Progress_Identity"))
                    assertFalse(seen.get().containsKey(name));
            }
            for (String path : java.util.List.of("/api/game/../admin", "/api/users/%2e%2e", "/api/game//models")) {
                var req = new MockHttpServletRequest("GET", path);
                var ex = assertThrows(org.springframework.web.server.ResponseStatusException.class,
                        () -> proxy.proxyRequest(req, null));
                assertEquals(400, ex.getStatusCode().value());
            }
        } finally { server.stop(0); }
    }
}
