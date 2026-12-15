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
    private final String webhookSecret;

    private final org.library.common.security.AccountAccess access;

    PaymentController(org.library.common.security.AccountAccess access, StripeCheckout checkout, @Value("${stripe.webhook.secret:}") String webhookSecret) {
        this.access = access;
        this.checkout = checkout;
        this.webhookSecret = webhookSecret;
    }

    @GetMapping({"/ping", "/api/payments/ping"})
    Map<String, String> ping() {
        return Map.of("message", "pong");
    }

    @GetMapping("/api/payments/status")
    Map<String, Object> status() {
        return Map.of("mode", "test", "configured", configured());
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
            // Test integration only. No account changes or fulfillment on redirects or duplicate events.
            log.info("Stripe test event {} ({})", event.getId(), event.getType());
            return ResponseEntity.noContent().build();
        } catch (SignatureVerificationException | RuntimeException ex) {
            return ResponseEntity.badRequest().build();
        }
    }
}
