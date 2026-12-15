package org.library.paymentbe;

import com.stripe.net.Webhook;
import org.junit.jupiter.api.Test;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.util.UUID;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

class PaymentControllerTest {
    private static final String SECRET = "whsec_fixture";
    private static final String BODY = "{\"id\":\"evt_fixture\",\"object\":\"event\",\"livemode\":false,\"type\":\"checkout.session.completed\"}";
    static class TestCheckout extends StripeCheckout {
        UUID received;
        boolean enabled;

        TestCheckout() { super("", "", ""); }
        @Override boolean ready() { return enabled; }
        @Override Checkout create(UUID requestId, String accountId) {
            received = requestId;
            return new Checkout("cs_test", "https://checkout.stripe.com/test");
        }
    }

    private final TestCheckout checkout = new TestCheckout();
    private final MockMvc api = MockMvcBuilders.standaloneSetup(new PaymentController(
            new org.library.common.security.AccountAccess("http://localhost", null) {
                @Override public Identity current() { return new Identity("test-id", "alice", "USER"); }
            }, checkout, SECRET)).build();

    @Test void disabledWithoutConfig() throws Exception {
        api.perform(get("/ping")).andExpect(status().isOk());
        api.perform(get("/api/payments/status")).andExpect(jsonPath("$.configured").value(false));
        api.perform(post("/api/payments/checkout").header("Idempotency-Key", UUID.randomUUID()))
                .andExpect(status().isServiceUnavailable());
        assertNull(checkout.received);
        assertFalse(new StripeCheckout("sk_live_fixture", "price_test", "https://example.org").ready());
        assertFalse(new StripeCheckout("sk_test_fixture", "price_test", "javascript:alert(1)").ready());
        assertTrue(new StripeCheckout("sk_test_fixture", "price_test", "https://example.org").ready());
    }

    @Test void checkoutRequiresRequestId() throws Exception {
        var id = UUID.randomUUID();
        checkout.enabled = true;
        api.perform(post("/api/payments/checkout")).andExpect(status().isBadRequest());
        api.perform(post("/api/payments/checkout").header("Idempotency-Key", id))
                .andExpect(status().isOk()).andExpect(jsonPath("$.id").value("cs_test"));
        assertEquals(id, checkout.received);
    }

    @Test void verifiesOriginalPayloadAndRejectsLiveEvents() throws Exception {
        String signature = Webhook.Signature.generateSignatureHeader(BODY, SECRET);
        api.perform(post("/api/payments/webhook").header("Stripe-Signature", signature).content(BODY))
                .andExpect(status().isNoContent());
        api.perform(post("/api/payments/webhook").header("Stripe-Signature", signature).content(BODY + " "))
                .andExpect(status().isBadRequest());
        String live = BODY.replace("false", "true");
        api.perform(post("/api/payments/webhook").header("Stripe-Signature",
                Webhook.Signature.generateSignatureHeader(live, SECRET)).content(live)).andExpect(status().isBadRequest());
    }
}
