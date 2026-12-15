package org.library.usersbe.service;

import com.nimbusds.jose.*;
import com.nimbusds.jose.crypto.MACSigner;
import com.nimbusds.jose.crypto.MACVerifier;
import com.nimbusds.jwt.JWTClaimsSet;
import com.nimbusds.jwt.SignedJWT;
import jakarta.servlet.http.HttpServletResponse;
import org.library.usersbe.model.*;
import org.library.usersbe.repository.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpHeaders;
import org.springframework.http.ResponseCookie;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.nio.charset.StandardCharsets;
import java.security.*;
import java.text.ParseException;
import java.time.*;
import java.util.*;

@Service
public class SessionManager {
    public static final String ACCESS = "chess_access";
    public static final String REFRESH = "chess_refresh";
    private static final String ISSUER = "chess-users";
    private static final String AUDIENCE = "chess-api";
    private static final Duration ACCESS_TTL = Duration.ofMinutes(15);
    private final SecureRandom random = new SecureRandom();
    private final LoginSessions sessions;
    private final UserRepository users;
    private final byte[] key;
    private final boolean secure;

    public SessionManager(LoginSessions sessions, UserRepository users,
            @Value("${CHESS_JWT_SECRET:}") String secret,
            @Value("${CHESS_SECURE_COOKIES:false}") boolean secure) {
        this.sessions = sessions;
        this.users = users;
        this.secure = secure;
        key = secret.isBlank() ? random.generateSeed(32) : Base64.getDecoder().decode(secret);
        if (key.length < 32) throw new IllegalStateException("CHESS_JWT_SECRET needs at least 32 random bytes");
    }

    private static String hash(String token) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256")
                    .digest(token.getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException ex) {
            throw new IllegalStateException(ex);
        }
    }

    private void cookie(HttpServletResponse response, String name, String value, Duration ttl) {
        String path = name.equals(REFRESH) ? "/api/users" : "/api";
        response.addHeader(HttpHeaders.SET_COOKIE, ResponseCookie.from(name, value).httpOnly(true)
                .secure(secure).sameSite("Strict").path(path).maxAge(ttl).build().toString());
    }

    @Transactional
    public void start(User user, HttpServletResponse response) {
        var row = new LoginSession();
        row.id = UUID.randomUUID();
        row.accountId = user.getUuid();
        row.expires = Instant.now().plus(Duration.ofDays(7));
        issue(row, response);
    }

    private void issue(LoginSession row, HttpServletResponse response) {
        Instant now = Instant.now();
        String refresh = row.id + "." + Base64.getUrlEncoder().withoutPadding().encodeToString(random.generateSeed(32));
        row.digest = hash(refresh);
        sessions.saveAndFlush(row);
        var claims = new JWTClaimsSet.Builder().subject(row.accountId.toString()).issuer(ISSUER)
                .audience(AUDIENCE).issueTime(Date.from(now)).expirationTime(Date.from(now.plus(ACCESS_TTL)))
                .jwtID(UUID.randomUUID().toString()).claim("sid", row.id.toString()).build();
        var jwt = new SignedJWT(new JWSHeader.Builder(JWSAlgorithm.HS256).type(JOSEObjectType.JWT).build(), claims);
        try {
            jwt.sign(new MACSigner(key));
        } catch (JOSEException ex) {
            throw new IllegalStateException(ex);
        }
        cookie(response, ACCESS, jwt.serialize(), ACCESS_TTL);
        cookie(response, REFRESH, refresh, Duration.between(now, row.expires));
    }

    @Transactional(readOnly = true)
    public User verify(String token) {
        if (token == null || token.length() > 2048) return null;
        try {
            var jwt = SignedJWT.parse(token);
            if (!JWSAlgorithm.HS256.equals(jwt.getHeader().getAlgorithm()) ||
                    !JOSEObjectType.JWT.equals(jwt.getHeader().getType()) || !jwt.verify(new MACVerifier(key))) return null;
            var claims = jwt.getJWTClaimsSet();
            if (!ISSUER.equals(claims.getIssuer()) || !claims.getAudience().contains(AUDIENCE)
                    || claims.getExpirationTime() == null || !claims.getExpirationTime().after(new Date())) return null;
            return sessions.findById(UUID.fromString(claims.getStringClaim("sid")))
                    .filter(row -> row.expires.isAfter(Instant.now()) && row.accountId.toString().equals(claims.getSubject()))
                    .map(row -> users.findByUuid(row.accountId)).orElse(null);
        } catch (ParseException | JOSEException | IllegalArgumentException ex) {
            return null;
        }
    }

    private Optional<LoginSession> locked(String refresh) {
        if (refresh == null || !refresh.matches("[a-f0-9-]{36}\\.[a-zA-Z0-9_-]{43}")) return Optional.empty();
        try {
            return sessions.findLockedById(UUID.fromString(refresh.substring(0, 36)))
                    .filter(row -> MessageDigest.isEqual(row.digest.getBytes(StandardCharsets.US_ASCII),
                            hash(refresh).getBytes(StandardCharsets.US_ASCII)));
        } catch (IllegalArgumentException ex) {
            return Optional.empty();
        }
    }

    @Transactional
    public User rotate(String refresh, HttpServletResponse response) {
        var row = locked(refresh).filter(s -> s.expires.isAfter(Instant.now())).orElse(null);
        if (row == null) return null;
        User user = users.findByUuid(row.accountId);
        if (user != null) issue(row, response);
        return user;
    }

    @Transactional
    public void logout(String refresh, String access, HttpServletResponse response) {
        locked(refresh).ifPresent(sessions::delete);
        if (verify(access) != null) {
            try {
                sessions.deleteById(UUID.fromString(SignedJWT.parse(access).getJWTClaimsSet().getStringClaim("sid")));
            } catch (ParseException ex) {
                throw new IllegalStateException(ex);
            }
        }
        cookie(response, ACCESS, "", Duration.ZERO);
        cookie(response, REFRESH, "", Duration.ZERO);
    }

    @Transactional
    public void revokeAll(UUID account) { sessions.deleteByAccountId(account); }

    @Scheduled(fixedDelay = 3600000)
    @Transactional
    public void cleanup() { sessions.deleteByExpiresBefore(Instant.now()); }
}
