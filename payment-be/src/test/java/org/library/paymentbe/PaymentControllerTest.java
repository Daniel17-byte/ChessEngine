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
        @Override boolean premiumReady() { return enabled; }
        UUID attempt;
        @Override Checkout subscribe(String account, UUID id) {
            attempt = id;
            return new Checkout("cs_test", "https://checkout.stripe.com/test");
        }
        @Override PremiumStore.Snapshot snapshot(String id) {
            return new PremiumStore.Snapshot("test-id",attempt.toString(),id,"cus_test","active",4102444800L,true);
        }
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
            }, checkout, store(), SECRET)).build();

    private static PremiumStore store() {
        try { return new PremiumStore("jdbc:h2:mem:"+UUID.randomUUID()+";DB_CLOSE_DELAY=-1"); }
        catch (java.sql.SQLException ex) { throw new AssertionError(ex); }
    }

    @Test void premiumLifecycle() throws Exception {
        var store = store();
        var reservedId = store.reserve("alice");
        assertEquals(reservedId, store.reserve("alice"));
        assertFalse(store.plan("alice").premium());
        var stripe = new TestCheckout() {
            int calls;
            @Override PremiumStore.Snapshot snapshot(String id) {
                calls++;
                return new PremiumStore.Snapshot("alice",reservedId.toString(),id,"cus_test",
                    calls==1?"active":"canceled",4102444800L,false);
            }
        };
        store.process("evt1","sub_test",stripe);
        store.process("evt1","sub_test",stripe);
        assertEquals(1,stripe.calls);
        assertTrue(store.plan("alice").premium());
        assertFalse(store.plan("bob").premium());
        assertNull(store.reserve("alice"));
        store.process("evt2","sub_test",stripe);
        assertFalse(store.plan("alice").premium());
        assertNotEquals(reservedId,store.reserve("alice"));
    }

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

    @Test void signedSubscriptionActivatesThemesOnlyAfterConfirmation() throws Exception {
        api.perform(post("/api/payments/subscribe")).andExpect(status().isServiceUnavailable());
        checkout.enabled = true;
        api.perform(post("/api/payments/subscribe")).andExpect(status().isOk());
        api.perform(get("/api/payments/themes")).andExpect(status().isForbidden());
        String payload = """
                {"id":"evt_premium","object":"event","livemode":false,"type":"customer.subscription.updated",
                 "data":{"object":{"id":"sub_123","object":"subscription"}}}
                """;
        String sig = Webhook.Signature.generateSignatureHeader(payload, SECRET);
        for (int i=0; i<2; i++)
            api.perform(post("/api/payments/webhook").header("Stripe-Signature",sig).content(payload))
                    .andExpect(status().isNoContent());
        api.perform(get("/api/payments/me")).andExpect(jsonPath("$.premium").value(true))
                .andExpect(jsonPath("$.ending").value(true));
        api.perform(get("/api/payments/themes")).andExpect(jsonPath("$.Midnight.dark").exists());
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
