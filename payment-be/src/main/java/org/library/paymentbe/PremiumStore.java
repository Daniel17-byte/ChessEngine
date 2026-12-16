package org.library.paymentbe;

import com.stripe.exception.StripeException;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import java.sql.*;
import java.time.Instant;
import java.util.UUID;

@Service
class PremiumStore {
    private final String url;
    record Snapshot(String account, String attempt, String subscription, String customer,
                    String status, long until, boolean ending) {}
    record Plan(String status, long until, boolean ending, boolean premium, boolean canManage) {}

    PremiumStore(@Value("${payment.db:jdbc:h2:file:./data/subscriptions}") String url) throws SQLException {
        this.url = url;
        try (var db = open(); var sql = db.createStatement()) {
            sql.execute("CREATE TABLE IF NOT EXISTS plans(account VARCHAR PRIMARY KEY, attempt VARCHAR UNIQUE, " +
                    "started BIGINT, subscription VARCHAR UNIQUE, customer VARCHAR, status VARCHAR, expires BIGINT, ending BOOLEAN)");
            sql.execute("CREATE TABLE IF NOT EXISTS receipts(event_id VARCHAR PRIMARY KEY, subscription VARCHAR, received BIGINT)");
        }
    }

    private Connection open() throws SQLException { return DriverManager.getConnection(url); }
    private long now() { return Instant.now().getEpochSecond(); }

    Plan plan(String account) throws SQLException {
        try (var db = open(); var q = db.prepareStatement("SELECT * FROM plans WHERE account=?")) {
            q.setString(1, account);
            try (var r = q.executeQuery()) {
                if (!r.next()) return new Plan("free",0,false,false,false);
                String status = r.getString("status");
                long end = r.getLong("expires");
                boolean active = ("active".equals(status) || "trialing".equals(status)) && end > now();
                return new Plan(status,end,r.getBoolean("ending"),active,r.getString("customer") != null);
            }
        }
    }

    String customer(String account) throws SQLException {
        try (var db = open(); var q = db.prepareStatement("SELECT customer FROM plans WHERE account=?")) {
            q.setString(1, account);
            try (var r = q.executeQuery()) { return r.next() ? r.getString(1) : null; }
        }
    }

    // One checkout per account while Stripe's checkout session is pending.
    synchronized UUID reserve(String account) throws SQLException {
        try (var db = open(); var q = db.prepareStatement("SELECT * FROM plans WHERE account=?")) {
            q.setString(1, account);
            try (var r = q.executeQuery()) {
                if (r.next()) {
                    String status = r.getString("status");
                    if ("pending".equals(status)) {
                        if (r.getLong("started") + 86400 > now()) return UUID.fromString(r.getString("attempt"));
                    } else if (!"canceled".equals(status) && !"incomplete_expired".equals(status)) return null;
                }
            }
            UUID attempt = UUID.randomUUID();
            try (var insert = db.prepareStatement("MERGE INTO plans KEY(account) VALUES(?,?,?,NULL,NULL,'pending',0,FALSE)")) {
                insert.setString(1,account);
                insert.setString(2,attempt.toString());
                insert.setLong(3,now());
                insert.executeUpdate();
            }
            return attempt;
        }
    }

    // Retrieve current state even for out-of-order deliveries. Commit the receipt and state together.
    synchronized void process(String event, String id, StripeCheckout stripe) throws SQLException, StripeException {
        try (var db = open(); var check = db.prepareStatement("SELECT 1 FROM receipts WHERE event_id=?")) {
            check.setString(1,event);
            try (var rs = check.executeQuery()) { if (rs.next()) return; }
            var sub = stripe.snapshot(id);
            if (sub == null) return;
            db.setAutoCommit(false);
            try (var save = db.prepareStatement("UPDATE plans SET subscription=?,customer=?,status=?,expires=?,ending=? " +
                    "WHERE account=? AND attempt=? AND (subscription IS NULL OR subscription=?)");
                 var receipt = db.prepareStatement("INSERT INTO receipts VALUES(?,?,?)")) {
                save.setString(1,sub.subscription());
                save.setString(2,sub.customer());
                save.setString(3,sub.status());
                save.setLong(4,sub.until());
                save.setBoolean(5,sub.ending());
                save.setString(6,sub.account());
                save.setString(7,sub.attempt());
                save.setString(8,id);
                if (save.executeUpdate() == 0) { db.rollback(); return; }
                receipt.setString(1,event);
                receipt.setString(2,id);
                receipt.setLong(3,now());
                receipt.executeUpdate();
                db.commit();
            } catch (SQLException ex) {
                db.rollback();
                throw ex;
            }
        }
    }
}
