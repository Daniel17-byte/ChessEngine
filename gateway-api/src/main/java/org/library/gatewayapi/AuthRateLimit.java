package org.library.gatewayapi;

import jakarta.servlet.*;
import jakarta.servlet.http.*;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;
import java.time.Instant;
import java.util.HashMap;
import java.util.Map;

@Component
class AuthRateLimit extends OncePerRequestFilter {
    private final Map<String, Integer> attempts = new HashMap<>();
    private long minute;

    private synchronized boolean allow(String address, long window) {
        if (window != minute) {
            attempts.clear();
            minute = window;
        }
        if (attempts.size() >= 10000 && !attempts.containsKey(address)) return false;
        return attempts.merge(address, 1, Integer::sum) <= 20;
    }

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response, FilterChain chain)
            throws ServletException, IOException {
        String path = request.getServletPath();
        long now = Instant.now().getEpochSecond();
        if ("POST".equals(request.getMethod()) && (path.equals("/api/users") || path.equals("/api/users/authenticate")
                || path.equals("/api/admin/session"))
                && !allow(request.getRemoteAddr(), now / 60)) {
            response.setStatus(429);
            response.setHeader("Retry-After", Long.toString(60 - now % 60));
            response.setContentType("application/json");
            response.getWriter().write("{\"error\":\"too_many_attempts\"}");
            return;
        }
        chain.doFilter(request, response);
    }
}
