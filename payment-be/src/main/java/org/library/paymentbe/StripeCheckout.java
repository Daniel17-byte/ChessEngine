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

    @Value("${stripe.premium.price.id:}")
    private String recurring = "";

    boolean premiumReady() {
        return valid(recurring);
    }

    boolean ready() {
        return valid(price);
    }

    private boolean valid(String price) {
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

    Checkout subscribe(String account, UUID attempt) throws StripeException {
        var params = SessionCreateParams.builder()
                .setMode(SessionCreateParams.Mode.SUBSCRIPTION)
                .setClientReferenceId(account)
                .setSubscriptionData(SessionCreateParams.SubscriptionData.builder()
                        .putMetadata("chess_account", account)
                        .putMetadata("chess_attempt", attempt.toString()).build())
                .setSuccessUrl(returnUrl + "?checkout=success")
                .setCancelUrl(returnUrl + "?checkout=cancel")
                .addLineItem(SessionCreateParams.LineItem.builder().setPrice(recurring).setQuantity(1L).build())
                .build();
        var options = RequestOptions.builder().setIdempotencyKey("premium-" + account + "-" + attempt).build();
        var session = client.v1().checkout().sessions().create(params, options);
        return new Checkout(session.getId(), session.getUrl());
    }

    String portal(String customer) throws StripeException {
        var params = com.stripe.param.billingportal.SessionCreateParams.builder()
                .setCustomer(customer).setReturnUrl(returnUrl).build();
        return client.v1().billingPortal().sessions().create(params).getUrl();
    }

    PremiumStore.Snapshot snapshot(String id) throws StripeException {
        var sub = client.v1().subscriptions().retrieve(id);
        var metadata = sub.getMetadata();
        if (!Boolean.FALSE.equals(sub.getLivemode()) || metadata == null ||
                !metadata.containsKey("chess_account") || !metadata.containsKey("chess_attempt")) return null;
        long end = sub.getItems().getData().stream()
                .filter(item -> recurring.equals(item.getPrice().getId()))
                .mapToLong(item -> item.getCurrentPeriodEnd()).max().orElse(0);
        return new PremiumStore.Snapshot(metadata.get("chess_account"), metadata.get("chess_attempt"),
                sub.getId(), sub.getCustomer(), end == 0 ? "invalid_price" : sub.getStatus(),
                end, Boolean.TRUE.equals(sub.getCancelAtPeriodEnd()));
    }
}
