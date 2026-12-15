package org.library.paymentbe;

import com.stripe.StripeClient;
import com.stripe.exception.StripeException;
import com.stripe.net.RequestOptions;
import com.stripe.param.checkout.SessionCreateParams;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import java.net.URI;
import java.util.UUID;

@Service
class StripeCheckout {
    private final StripeClient client;
    private final String price;
    private final String returnUrl;

    StripeCheckout(@Value("${stripe.secret.key:}") String key,
                   @Value("${stripe.price.id:}") String price,
                   @Value("${payment.return.url:}") String returnUrl) {
        this.client = key.matches("sk_test_[a-zA-Z0-9]+") ? new StripeClient(key) : null;
        this.price = price;
        this.returnUrl = returnUrl;
    }

    boolean ready() {
        if (client == null || !price.matches("price_[a-zA-Z0-9]+")) return false;
        try {
            URI uri = URI.create(returnUrl);
            return uri.getHost() != null && uri.getUserInfo() == null && uri.getRawQuery() == null
                    && uri.getFragment() == null && ("https".equals(uri.getScheme()) || "http".equals(uri.getScheme()));
        } catch (IllegalArgumentException ex) {
            return false;
        }
    }

    record Checkout(String id, String url) {}

    Checkout create(UUID requestId, String accountId) throws StripeException {
        var params = SessionCreateParams.builder()
                .setClientReferenceId(accountId)
                .setMode(SessionCreateParams.Mode.PAYMENT)
                .setSuccessUrl(returnUrl + "?checkout=success&session_id={CHECKOUT_SESSION_ID}")
                .setCancelUrl(returnUrl + "?checkout=cancel")
                .addLineItem(SessionCreateParams.LineItem.builder().setPrice(price).setQuantity(1L).build())
                .build();
        var options = RequestOptions.builder().setIdempotencyKey("chess-checkout-" + accountId + "-" + requestId).build();
        var session = client.v1().checkout().sessions().create(params, options);
        return new Checkout(session.getId(), session.getUrl());
    }
}
