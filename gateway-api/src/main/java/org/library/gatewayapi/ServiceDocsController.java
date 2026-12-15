package org.library.gatewayapi;

import com.fasterxml.jackson.databind.node.ObjectNode;
import io.swagger.v3.oas.annotations.Hidden;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.PropertySource;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.client.RestClientException;
import org.springframework.web.client.RestTemplate;
import org.springframework.web.server.ResponseStatusException;

import java.net.http.HttpClient;
import java.time.Duration;
import java.util.Map;
import org.springframework.http.client.JdkClientHttpRequestFactory;

@Hidden
@RestController
@PropertySource("classpath:api-docs.properties")
@ConditionalOnProperty(name = "springdoc.api-docs.enabled", matchIfMissing = true)
class ServiceDocsController {
    private final Map<String, String> services;
    private final RestTemplate client;

    ServiceDocsController(@Value("${users.service.base-url}") String users,
                          @Value("${stats.service.base-url}") String stats,
                          @Value("${matchmaking.service.base-url}") String matchmaking,
                          @Value("${payment.service.base-url}") String payments) {
        services = Map.of("users", users, "stats", stats, "matchmaking", matchmaking, "payments", payments);
        var http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(3)).build();
        var factory = new JdkClientHttpRequestFactory(http);
        factory.setReadTimeout(Duration.ofSeconds(10));
        client = new RestTemplate(factory);
    }

    @GetMapping("/v3/services/{service}")
    ObjectNode specification(@PathVariable String service) {
        String base = services.get(service);
        if (base == null) throw new ResponseStatusException(HttpStatus.NOT_FOUND);
        try {
            var spec = client.getForObject(base.replaceFirst("/+$", "") + "/v3/api-docs", ObjectNode.class);
            if (spec == null || !spec.has("openapi")) throw new ResponseStatusException(HttpStatus.BAD_GATEWAY);
            spec.putArray("servers").addObject().put("url", "/");
            spec.withObject("/info").put("title", "Chess Engine · " + service);
            spec.path("paths").properties().removeIf(entry -> !entry.getKey().startsWith("/api/")
                    || entry.getKey().startsWith("/api/ping/"));
            return spec;
        } catch (RestClientException ex) {
            throw new ResponseStatusException(HttpStatus.BAD_GATEWAY, null, ex);
        }
    }
}
