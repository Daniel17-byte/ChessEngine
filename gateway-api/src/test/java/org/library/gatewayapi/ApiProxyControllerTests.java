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
}
