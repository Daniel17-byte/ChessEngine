package org.library.matchmakingbe.controller;

import lombok.RequiredArgsConstructor;
import org.library.matchmakingbe.model.Match;
import org.library.matchmakingbe.service.MatchService;
import org.springframework.web.bind.annotation.*;

import java.util.List;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.charset.StandardCharsets;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.web.server.ResponseStatusException;
import org.library.matchmakingbe.util.MatchStatus;

@RestController
@RequestMapping("/api/matches")
@RequiredArgsConstructor
public class MatchController {
    private final MatchService matchService;
    private final org.library.common.security.AccountAccess access;

    @Value("${CHESS_PROGRESS_KEY:/run/secrets/progress_key}")
    private String keyPath;

    // Guest identifiers are bearer credentials. Never expose them to opponents or spectators.
    public record View(Long id, String playerOneId, String playerTwoId, MatchStatus status) {
        private static String display(String id) {
            return id != null && id.startsWith("guest-") ? "guest" : id;
        }
        static View of(Match match) {
            return new View(match.getId(), display(match.getPlayerOneId()), display(match.getPlayerTwoId()), match.getStatus());
        }
    }

    public record SeatRequest(String playerId) {}
    public record Seat(String color, String ticket, String opponent) {}

    @PostMapping("/{id}/seat")
    public Seat seat(@PathVariable Long id, @RequestBody SeatRequest body) {
        String player = body.playerId();
        if (player == null || player.isBlank()) throw new ResponseStatusException(HttpStatus.BAD_REQUEST);
        access.playerName(player);
        Match match = matchService.getMatchById(id);
        boolean white = player.equals(match.getPlayerOneId());
        if (match.getStatus() != MatchStatus.ONGOING || (!white && !player.equals(match.getPlayerTwoId())))
            throw new ResponseStatusException(HttpStatus.FORBIDDEN);
        String color = white ? "white" : "black";
        long issued = System.currentTimeMillis();
        String message = "seat:" + id + ":" + player + ":" + color + ":" + issued;
        try {
            byte[] key = Files.readString(Path.of(keyPath)).trim().getBytes(StandardCharsets.UTF_8);
            if (key.length < 32) throw new java.io.IOException();
            var mac = javax.crypto.Mac.getInstance("HmacSHA256");
            mac.init(new javax.crypto.spec.SecretKeySpec(key, "HmacSHA256"));
            String signature = java.util.HexFormat.of().formatHex(mac.doFinal(message.getBytes(StandardCharsets.UTF_8)));
            return new Seat(color, issued + "." + signature,
                    View.display(white ? match.getPlayerTwoId() : match.getPlayerOneId()));
        } catch (java.io.IOException | java.security.GeneralSecurityException ex) {
            throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE);
        }
    }

    @PostMapping("/create")
    public View create(@RequestParam String playerOneId) {
        access.playerName(playerOneId);
        return View.of(matchService.createMatch(playerOneId));
    }

    @PostMapping("/join/{id}")
    public View join(@PathVariable Long id, @RequestParam String playerTwoId) {
        access.playerName(playerTwoId);
        return View.of(matchService.joinMatch(id, playerTwoId));
    }

    @GetMapping("/{id}")
    public View getById(@PathVariable Long id) {
        return View.of(matchService.getMatchById(id));
    }

    @GetMapping
    public List<View> all() {
        return matchService.getAllMatches().stream().map(View::of).toList();
    }
}
