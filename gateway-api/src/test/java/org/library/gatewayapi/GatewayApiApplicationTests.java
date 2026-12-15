package org.library.gatewayapi;

import org.junit.jupiter.api.Test;
import org.springframework.boot.test.context.SpringBootTest;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.test.web.servlet.MockMvc;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

@SpringBootTest
@AutoConfigureMockMvc
class GatewayApiApplicationTests {
    @Autowired MockMvc api;

    @Test
    void publishesServiceContract() throws Exception {
        api.perform(get("/v3/api-docs"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.paths['/api/ping/ping']").exists());
    }

    @Test
    void unknownDocumentationTargetIsRejected() throws Exception {
        api.perform(get("/v3/services/unknown").header("X-Request-ID", "chess-42"))
                .andExpect(status().isNotFound())
                .andExpect(header().string("X-Request-ID", "chess-42"))
                .andExpect(jsonPath("$.error").value("NOT_FOUND"))
                .andExpect(jsonPath("$.requestId").value("chess-42"));
    }

    @Test
    void listsServicesInSwaggerUi() throws Exception {
        api.perform(get("/v3/api-docs/swagger-config"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.urls.length()").value(5));
    }
}
