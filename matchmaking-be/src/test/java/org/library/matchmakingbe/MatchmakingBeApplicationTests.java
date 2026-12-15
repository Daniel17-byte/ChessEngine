package org.library.matchmakingbe;

import org.junit.jupiter.api.Test;
import org.springframework.boot.test.context.SpringBootTest;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.test.web.servlet.MockMvc;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

@SpringBootTest
@AutoConfigureMockMvc
class MatchmakingBeApplicationTests {
    @Autowired MockMvc api;

    @Test
    void publishesServiceContract() throws Exception {
        api.perform(get("/v3/api-docs"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.paths['/api/matchmaking/join']").exists());
    }

    @Test void guestsCanCheckTheirQueueButCannotClaimAnAccount() throws Exception {
        api.perform(get("/api/matchmaking/status/guest-0123456789abcdef0123456789abcdef"))
                .andExpect(status().isOk());
        api.perform(get("/api/matchmaking/status/00000000-0000-0000-0000-000000000001"))
                .andExpect(status().isUnauthorized());
    }
}
