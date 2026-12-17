package org.library.gatewayapi;

import jakarta.servlet.http.HttpServletRequest;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.*;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestMethod;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.client.HttpStatusCodeException;
import org.springframework.web.client.RestTemplate;

import io.swagger.v3.oas.annotations.Hidden;
import org.library.common.security.ApiHeadersFilter;
import org.library.common.security.AccountAccess;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
import org.springframework.web.server.ResponseStatusException;
import java.util.List;
import java.util.Map;

@Hidden
@RestController
public class ApiProxyController {

    private static final List<String> SKIPPED_REQUEST_HEADERS = List.of("host", "content-length", "connection",
            "transfer-encoding", "upgrade", "expect", "te", "trailer", "proxy-authorization", "proxy-connection",
            "forwarded", "x-real-ip", "x-progress-identity", "cookie", "authorization");
    private static final List<String> SKIPPED_RESPONSE_HEADERS = List.of("transfer-encoding", "connection", "content-length", "x-request-id");

    @Value("${CHESS_PROGRESS_KEY:/run/secrets/progress_key}")
    private String progressKey;

    private final RestTemplate restTemplate;
    private final String usersServiceBaseUrl;
    private final String statsServiceBaseUrl;
    private final String matchmakingServiceBaseUrl;
    private final String paymentServiceBaseUrl;
    private final String aiEngineServiceBaseUrl;

    public ApiProxyController(
            RestTemplate restTemplate,
            @Value("${users.service.base-url}") String usersServiceBaseUrl,
            @Value("${stats.service.base-url}") String statsServiceBaseUrl,
            @Value("${matchmaking.service.base-url}") String matchmakingServiceBaseUrl,
            @Value("${payment.service.base-url}") String paymentServiceBaseUrl,
            @Value("${ai.engine.service.base-url}") String aiEngineServiceBaseUrl
    ) {
        this.restTemplate = restTemplate;
        this.usersServiceBaseUrl = trimTrailingSlash(usersServiceBaseUrl);
        this.statsServiceBaseUrl = trimTrailingSlash(statsServiceBaseUrl);
        this.matchmakingServiceBaseUrl = trimTrailingSlash(matchmakingServiceBaseUrl);
        this.paymentServiceBaseUrl = trimTrailingSlash(paymentServiceBaseUrl);
        this.aiEngineServiceBaseUrl = trimTrailingSlash(aiEngineServiceBaseUrl);
    }

    @RequestMapping(
            value = {
                    "/api/users/**",
                    "/api/stats/**",
                    "/api/matchmaking/**",
                    "/api/matches/**",
                    "/api/game/**",
                    "/api/admin/**",
                    "/api/payment/**",
                    "/api/payments/**"
            },
            method = {
                    RequestMethod.GET,
                    RequestMethod.POST,
                    RequestMethod.PUT,
                    RequestMethod.PATCH,
                    RequestMethod.DELETE,
                    RequestMethod.OPTIONS
            }
    )
    public ResponseEntity<byte[]> proxyRequest(HttpServletRequest request, @RequestBody(required = false) byte[] body) {
        HttpMethod method = HttpMethod.valueOf(request.getMethod());
        String path = request.getRequestURI();

        String lower = path.toLowerCase(java.util.Locale.ROOT);
        if (path.contains("//") || path.contains(";") || path.contains("\\")
                || lower.matches(".*%(2e|2f|5c|25|3b).*") || (path + "/").contains("/../")
                || (path + "/").contains("/./")) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST);
        }
        String targetBaseUrl = resolveTargetBaseUrl(path);
        if (targetBaseUrl == null) {
            throw new ResponseStatusException(HttpStatus.NOT_FOUND);
        }

        String query = request.getQueryString();
        String targetUrl = targetBaseUrl + path + (query == null ? "" : "?" + query);

        HttpHeaders headers = copyRequestHeaders(request);
        // A missing access cookie must yield 401 so the UI can refresh the session.
        if ((path.startsWith("/api/game/progress/") || path.startsWith("/api/game/puzzles/"))
                && "1".equals(request.getHeader("X-Chess-Request"))) {
            var actor = new AccountAccess(usersServiceBaseUrl, request).current();
            try {
                String name = Base64.getUrlEncoder().encodeToString(actor.username().getBytes(StandardCharsets.UTF_8));
                String identity = actor.uuid() + "." + name + "." + System.currentTimeMillis();
                var mac = javax.crypto.Mac.getInstance("HmacSHA256");
                String key = Files.readString(Path.of(progressKey)).trim();
                if (key.length() < 32) throw new java.io.IOException();
                mac.init(new javax.crypto.spec.SecretKeySpec(key.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
                headers.set("X-Progress-Identity", identity + "." +
                        java.util.HexFormat.of().formatHex(mac.doFinal(identity.getBytes(StandardCharsets.UTF_8))));
            } catch (java.io.IOException | java.security.GeneralSecurityException ex) {
                throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE);
            }
        }
        // Only the owning service receives each session credential.
        boolean users = path.equals("/api/users") || path.startsWith("/api/users/");
        boolean admin = path.equals("/api/admin") || path.startsWith("/api/admin/");
        boolean game = path.equals("/api/game") || path.startsWith("/api/game/");
        var cookies = new java.util.ArrayList<String>();
        var incoming = request.getCookies();
        if (incoming != null) {
            for (var cookie : incoming) {
                String name = cookie.getName();
                if ((admin && name.equals("chess_admin"))
                        || (users && name.equals("chess_refresh"))
                        || (!admin && !game && name.equals("chess_access"))) {
                    cookies.add(name + "=" + cookie.getValue());
                }
            }
        }
        if (!cookies.isEmpty()) headers.set(HttpHeaders.COOKIE, String.join("; ", cookies));
        Object requestId = request.getAttribute(ApiHeadersFilter.REQUEST_ID);
        if (requestId != null) headers.set(ApiHeadersFilter.REQUEST_ID, requestId.toString());
        // Forward the resolved public origin. Spring's ForwardedHeaderFilter
        // consumes the incoming forwarding headers before this controller runs.
        String publicHost = request.getServerName();
        int publicPort = request.getServerPort();
        if (!(request.getScheme().equals("http") && publicPort == 80)
                && !(request.getScheme().equals("https") && publicPort == 443)) {
            publicHost += ":" + publicPort;
        }
        headers.set("X-Forwarded-Host", publicHost);
        headers.set("X-Forwarded-Proto", request.getScheme());
        // Browser CORS is enforced at this gateway. Other Spring services receive
        // server-to-server requests; retain Origin for the AI admin CSRF check.
        if (!path.startsWith("/api/admin") && !path.startsWith("/api/game/")) {
            headers.remove(HttpHeaders.ORIGIN);
        }
        HttpEntity<byte[]> entity = new HttpEntity<>(body == null ? new byte[0] : body, headers);

        try {
            ResponseEntity<byte[]> upstreamResponse = restTemplate.exchange(targetUrl, method, entity, byte[].class);
            return ResponseEntity.status(upstreamResponse.getStatusCode())
                    .headers(copyResponseHeaders(upstreamResponse.getHeaders()))
                    .body(upstreamResponse.getBody());
        } catch (HttpStatusCodeException ex) {
            return ResponseEntity.status(ex.getStatusCode())
                    .headers(copyResponseHeaders(ex.getResponseHeaders()))
                    .body(ex.getResponseBodyAsByteArray());
        } catch (org.springframework.web.client.RestClientException ex) {
            throw new ResponseStatusException(HttpStatus.BAD_GATEWAY, null, ex);
        }
    }

    private String resolveTargetBaseUrl(String path) {
        if (path.startsWith("/api/users/")) return usersServiceBaseUrl;
        if (path.equals("/api/users")) return usersServiceBaseUrl;

        if (path.startsWith("/api/stats/")) return statsServiceBaseUrl;
        if (path.equals("/api/stats")) return statsServiceBaseUrl;

        if (path.startsWith("/api/matchmaking/") || path.equals("/api/matchmaking")) return matchmakingServiceBaseUrl;
        if (path.startsWith("/api/matches/") || path.equals("/api/matches")) return matchmakingServiceBaseUrl;

        if (path.startsWith("/api/game/") || path.equals("/api/game")) return aiEngineServiceBaseUrl;
        if (path.startsWith("/api/admin/") || path.equals("/api/admin")) return aiEngineServiceBaseUrl;

        if (path.startsWith("/api/payment/") || path.equals("/api/payment")) return paymentServiceBaseUrl;
        if (path.startsWith("/api/payments/") || path.equals("/api/payments")) return paymentServiceBaseUrl;

        return null;
    }

    private HttpHeaders copyRequestHeaders(HttpServletRequest request) {
        HttpHeaders headers = new HttpHeaders();
        request.getHeaderNames().asIterator().forEachRemaining(headerName -> {
            String normalized = headerName.toLowerCase(java.util.Locale.ROOT);
            if (normalized.contains("_") || normalized.startsWith("x-forwarded-")
                    || SKIPPED_REQUEST_HEADERS.contains(normalized)) {
                return;
            }
            request.getHeaders(headerName).asIterator().forEachRemaining(value -> headers.add(headerName, value));
        });
        return headers;
    }

    private HttpHeaders copyResponseHeaders(HttpHeaders upstreamHeaders) {
        HttpHeaders headers = new HttpHeaders();
        if (upstreamHeaders == null) {
            return headers;
        }

        for (Map.Entry<String, List<String>> entry : upstreamHeaders.entrySet()) {
            String headerName = entry.getKey();
            if (headerName == null || headerName.toLowerCase().startsWith("access-control-") || SKIPPED_RESPONSE_HEADERS.contains(headerName.toLowerCase())) {
                continue;
            }
            headers.put(headerName, entry.getValue());
        }
        return headers;
    }

    private String trimTrailingSlash(String url) {
        if (url.endsWith("/")) {
            return url.substring(0, url.length() - 1);
        }
        return url;
    }
}

