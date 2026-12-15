package org.library.usersbe.security;

import jakarta.servlet.*;
import jakarta.servlet.http.*;
import org.library.usersbe.model.User;
import org.library.usersbe.service.SessionManager;
import org.springframework.context.annotation.*;
import org.springframework.http.HttpMethod;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.config.http.SessionCreationPolicy;
import org.springframework.security.core.authority.SimpleGrantedAuthority;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.security.web.SecurityFilterChain;
import org.springframework.security.web.authentication.UsernamePasswordAuthenticationFilter;
import org.springframework.web.filter.OncePerRequestFilter;
import org.springframework.web.util.WebUtils;

import java.io.IOException;
import java.util.List;

@Configuration
public class SecurityConfig {
    @Bean
    SecurityFilterChain securityFilterChain(HttpSecurity http, SessionManager sessions) throws Exception {
        return http.sessionManagement(s -> s.sessionCreationPolicy(SessionCreationPolicy.STATELESS))
                .csrf(csrf -> csrf.disable()) // Strict cookies + mandatory custom header on all unsafe requests.
                .logout(logout -> logout.disable())
                .requestCache(cache -> cache.disable())
                .addFilterBefore(new OncePerRequestFilter() {
                    @Override protected void doFilterInternal(HttpServletRequest req, HttpServletResponse res,
                            FilterChain chain) throws ServletException, IOException {
                        if (!List.of("GET", "HEAD", "OPTIONS").contains(req.getMethod())
                                && !"1".equals(req.getHeader("X-Chess-Request"))) {
                            res.sendError(403);
                            return;
                        }
                        Cookie cookie = WebUtils.getCookie(req, SessionManager.ACCESS);
                        User user = cookie == null ? null : sessions.verify(cookie.getValue());
                        if (user != null) {
                            String role = user.getRole() == null ? "USER" : user.getRole().apiName();
                            SecurityContextHolder.getContext().setAuthentication(
                                    UsernamePasswordAuthenticationToken.authenticated(user.getUuid(), null,
                                            List.of(new SimpleGrantedAuthority("ROLE_" + role))));
                        }
                        chain.doFilter(req, res);
                    }
                }, UsernamePasswordAuthenticationFilter.class)
                .exceptionHandling(e -> e.authenticationEntryPoint((req, res, ex) -> res.sendError(401)))
                .authorizeHttpRequests(auth -> auth
                        .requestMatchers(HttpMethod.GET, "/actuator/health/**", "/actuator/prometheus").permitAll()
                        .requestMatchers(HttpMethod.OPTIONS, "/**").permitAll()
                        .requestMatchers("/error", "/api/ping/**", "/swagger-ui/**", "/swagger-ui.html", "/v3/api-docs/**").permitAll()
                        .requestMatchers(HttpMethod.POST, "/api/users", "/api/users/authenticate",
                                "/api/users/refresh", "/api/users/logout").permitAll()
                        .requestMatchers(HttpMethod.GET, "/api/users").hasRole("ADMIN")
                        .requestMatchers("/api/users/simulate/**").hasRole("ADMIN")
                        .requestMatchers("/api/users/**").hasAnyRole("USER", "PREMIUM", "ADMIN")
                        .anyRequest().denyAll()).build();
    }
}
