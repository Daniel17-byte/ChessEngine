package org.library.gatewayapi;

import org.junit.jupiter.api.Test;
import org.springframework.mock.web.*;
import static org.junit.jupiter.api.Assertions.*;

class AuthRateLimitTest {
    @org.junit.jupiter.params.ParameterizedTest
    @org.junit.jupiter.params.provider.ValueSource(strings={"/api/users/authenticate", "/api/admin/session", "/api/users"})
    void limitsAuthenticationPerAddress(String path) throws Exception {
        var filter = new AuthRateLimit();
        for (int i = 0; i < 22; i++) {
            var req = new MockHttpServletRequest("POST", path);
            req.setServletPath(path);
            req.setRemoteAddr(i == 21 ? "127.0.0.2" : "127.0.0.1");
            var res = new MockHttpServletResponse();
            filter.doFilter(req, res, new MockFilterChain());
            assertEquals(i == 20 ? 429 : 200, res.getStatus());
        }
    }
}
