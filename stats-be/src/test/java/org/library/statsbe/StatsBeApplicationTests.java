package org.library.statsbe;

import org.junit.jupiter.api.Test;
import org.springframework.boot.test.context.SpringBootTest;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.test.web.servlet.MockMvc;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

@SpringBootTest
@AutoConfigureMockMvc
class StatsBeApplicationTests {
    @Autowired MockMvc api;

    @Test
    void publishesServiceContract() throws Exception {
        api.perform(get("/v3/api-docs"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.paths['/api/stats/all']").exists());
    }

    @Test void anonymousStatsWriteRejected() throws Exception {
        api.perform(org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post("/api/stats/win/alice")
                .header("X-Chess-Request", "1")).andExpect(status().isUnauthorized());
    }
}
