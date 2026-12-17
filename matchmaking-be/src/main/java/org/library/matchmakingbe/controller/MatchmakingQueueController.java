package org.library.matchmakingbe.controller;

import org.library.matchmakingbe.dto.QueueStatusResponse;
import org.library.matchmakingbe.service.MatchmakingQueueService;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.util.Map;
import org.springframework.http.HttpStatus;
import org.springframework.web.server.ResponseStatusException;

@RestController
@RequestMapping("/api/matchmaking")
public class MatchmakingQueueController {

    public record JoinRequest(String playerId, String playerName, Integer rating) {}
    public record LeaveRequest(String playerId) {}

    private final MatchmakingQueueService queueService;

    private final org.library.common.security.AccountAccess access;

    public MatchmakingQueueController(MatchmakingQueueService queueService, org.library.common.security.AccountAccess access) {
        this.access = access;
        this.queueService = queueService;
    }

    /**
     * POST /api/matchmaking/join
     * Body: { "playerId": "123", "playerName": "Daniel", "rating": 1200 }
     *
     * Player joins the matchmaking queue. If another player is waiting,
     * a match is created immediately.
     */
    @PostMapping("/join")
    public ResponseEntity<QueueStatusResponse> joinQueue(@RequestBody JoinRequest body) {
        String playerId = body.playerId();
        int rating = body.rating() == null ? 1200 : body.rating();

        if (playerId == null || playerId.isBlank()) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST);
        }

        QueueStatusResponse response = queueService.joinQueue(playerId, access.playerName(playerId), rating);
        return ResponseEntity.ok(response);
    }

    /**
     * POST /api/matchmaking/leave
     * Body: { "playerId": "123" }
     *
     * Player leaves the matchmaking queue.
     */
    @PostMapping("/leave")
    public ResponseEntity<QueueStatusResponse> leaveQueue(@RequestBody LeaveRequest body) {
        String playerId = body.playerId();

        if (playerId == null || playerId.isBlank()) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST);
        }

        access.playerName(playerId);
        QueueStatusResponse response = queueService.leaveQueue(playerId);
        return ResponseEntity.ok(response);
    }

    /**
     * GET /api/matchmaking/status/{playerId}
     *
     * Get the current queue status for a player.
     * Returns: QUEUED, MATCHED (with matchId), or NOT_IN_QUEUE
     */
    @PostMapping("/status")
    public ResponseEntity<QueueStatusResponse> status(@RequestBody LeaveRequest body) {
        return getStatus(body.playerId());
    }

    @GetMapping("/status/{playerId}")
    public ResponseEntity<QueueStatusResponse> getStatus(@PathVariable String playerId) {
        access.playerName(playerId);
        QueueStatusResponse response = queueService.getQueueStatus(playerId);
        return ResponseEntity.ok(response);
    }

    /**
     * GET /api/matchmaking/queue-size
     *
     * Get the number of players currently waiting in queue.
     */
    @GetMapping("/queue-size")
    public ResponseEntity<Map<String, Integer>> getQueueSize() {
        return ResponseEntity.ok(Map.of("size", queueService.getQueueSize()));
    }
}

