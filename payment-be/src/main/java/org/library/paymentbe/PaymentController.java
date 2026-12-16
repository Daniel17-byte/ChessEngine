package org.library.paymentbe;

import com.stripe.exception.SignatureVerificationException;
import com.stripe.exception.StripeException;
import com.stripe.net.Webhook;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.nio.charset.StandardCharsets;
import java.util.Map;
import java.util.UUID;

@RestController
class PaymentController {
    private static final Logger log = LoggerFactory.getLogger(PaymentController.class);
    private final StripeCheckout checkout;
    private final PremiumStore store;
    private final String webhookSecret;

    private final org.library.common.security.AccountAccess access;

    PaymentController(org.library.common.security.AccountAccess access, StripeCheckout checkout, PremiumStore store, @Value("${stripe.webhook.secret:}") String webhookSecret) {
        this.access = access;
        this.store = store;
        this.checkout = checkout;
        this.webhookSecret = webhookSecret;
    }

    @GetMapping({"/ping", "/api/payments/ping"})
    Map<String, String> ping() {
        return Map.of("message", "pong");
    }

    @GetMapping("/api/payments/status")
    Map<String, Object> status() {
        return Map.of("mode", "test", "configured", configured(), "premiumConfigured", premiumReady());
    }

    private boolean configured() {
        return checkout.ready() && webhookSecret.startsWith("whsec_") && webhookSecret.length() > 6;
    }

    @PostMapping("/api/payments/checkout")
    ResponseEntity<?> checkout(@RequestHeader("Idempotency-Key") UUID requestId) {
        if (!configured()) return ResponseEntity.status(503).body(Map.of("error", "payments_disabled"));
        try {
            return ResponseEntity.ok(checkout.create(requestId, access.current().uuid()));
        } catch (StripeException ex) {
            log.warn("Checkout failed, Stripe request ID {}", ex.getRequestId());
            return ResponseEntity.status(502).body(Map.of("error", "checkout_failed"));
        }
    }

    private boolean premiumReady() {
        return checkout.premiumReady() && webhookSecret.startsWith("whsec_") && webhookSecret.length() > 6;
    }

    @GetMapping("/api/payments/me")
    PremiumStore.Plan plan() throws java.sql.SQLException {
        return store.plan(access.current().uuid());
    }

    @GetMapping("/api/payments/themes")
    ResponseEntity<?> themes() throws java.sql.SQLException {
        if (!plan().premium()) return ResponseEntity.status(403).build();
        return ResponseEntity.ok(Map.of(
                "Amethyst", Map.of("light","#ede4fa", "dark","#86699f"),
                "Midnight", Map.of("light","#b5ccdc", "dark","#354967")));
    }

    @PostMapping("/api/payments/subscribe")
    ResponseEntity<?> subscribe() throws java.sql.SQLException {
        if (!premiumReady()) return ResponseEntity.status(503).build();
        String account = access.current().uuid();
        var attempt = store.reserve(account);
        if (attempt == null) return ResponseEntity.status(409).build();
        try {
            return ResponseEntity.ok(checkout.subscribe(account,attempt));
        } catch (StripeException ex) {
            return ResponseEntity.status(502).build();
        }
    }

    @PostMapping("/api/payments/portal")
    ResponseEntity<?> portal() throws java.sql.SQLException {
        if (!premiumReady()) return ResponseEntity.status(503).build();
        var customer = store.customer(access.current().uuid());
        if (customer == null) return ResponseEntity.notFound().build();
        try {
            return ResponseEntity.ok(Map.of("url",checkout.portal(customer)));
        } catch (StripeException ex) {
            return ResponseEntity.status(502).build();
        }
    }

    @PostMapping("/api/payments/webhook")
    ResponseEntity<Void> webhook(@RequestHeader("Stripe-Signature") String signature, @RequestBody byte[] body) {
        if (!webhookSecret.startsWith("whsec_") || webhookSecret.length() <= 6) {
            return ResponseEntity.status(503).build();
        }
        try {
            var event = Webhook.constructEvent(new String(body, StandardCharsets.UTF_8), signature, webhookSecret);
            if (event == null || event.getId() == null || event.getType() == null
                    || !Boolean.FALSE.equals(event.getLivemode())) {
                return ResponseEntity.badRequest().build();
            }
            if (event.getType().startsWith("customer.subscription.")) {
                if (!premiumReady()) return ResponseEntity.status(503).build();
                var id = new com.fasterxml.jackson.databind.ObjectMapper().readTree(body).at("/data/object/id").asText();
                if (!id.matches("sub_[a-zA-Z0-9]+")) return ResponseEntity.badRequest().build();
                store.process(event.getId(),id,checkout);
            }
            log.info("Stripe test event {} ({})", event.getId(), event.getType());
            return ResponseEntity.noContent().build();
        } catch (StripeException | java.sql.SQLException ex) {
            if (ex instanceof SignatureVerificationException) return ResponseEntity.badRequest().build();
            return ResponseEntity.status(503).build();
        } catch (java.io.IOException | RuntimeException ex) {
            return ResponseEntity.badRequest().build();
        }
    }
}
