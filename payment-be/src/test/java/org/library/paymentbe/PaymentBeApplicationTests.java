package org.library.paymentbe;

import org.junit.jupiter.api.Test;
import org.springframework.boot.test.context.SpringBootTest;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.test.web.servlet.MockMvc;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

@SpringBootTest
@AutoConfigureMockMvc
class PaymentBeApplicationTests {
    @Autowired MockMvc api;

    @Test
    void publishesServiceContract() throws Exception {
        api.perform(get("/v3/api-docs"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.paths['/api/payments/checkout']").exists());
    }

    @Test
    void invalidIdIsReplacedAndBadRequestDoesNotExposeDetails() throws Exception {
        api.perform(org.springframework.test.web.servlet.request.MockMvcRequestBuilders
                        .post("/api/payments/checkout").header("X-Request-ID", "invalid value"))
                .andExpect(status().isBadRequest())
                .andExpect(header().string("X-Content-Type-Options", "nosniff"))
                .andExpect(jsonPath("$.requestId").value(org.hamcrest.Matchers.matchesPattern("[a-f0-9-]{36}")))
                .andExpect(jsonPath("$.message").value("Bad Request"));
    }
}
