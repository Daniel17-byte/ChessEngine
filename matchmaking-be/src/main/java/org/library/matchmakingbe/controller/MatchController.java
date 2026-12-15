package org.library.matchmakingbe.controller;

import lombok.RequiredArgsConstructor;
import org.library.matchmakingbe.model.Match;
import org.library.matchmakingbe.service.MatchService;
import org.springframework.web.bind.annotation.*;

import java.util.List;

@RestController
@RequestMapping("/api/matches")
@RequiredArgsConstructor
public class MatchController {
    private final MatchService matchService;
    private final org.library.common.security.AccountAccess access;

    @PostMapping("/create")
    public Match create(@RequestParam String playerOneId) {
        access.playerName(playerOneId);
        return matchService.createMatch(playerOneId);
    }

    @PostMapping("/join/{id}")
    public Match join(@PathVariable Long id, @RequestParam String playerTwoId) {
        access.playerName(playerTwoId);
        return matchService.joinMatch(id, playerTwoId);
    }

    @GetMapping("/{id}")
    public Match getById(@PathVariable Long id) {
        return matchService.getMatchById(id);
    }

    @GetMapping
    public List<Match> all() {
        return matchService.getAllMatches();
    }
}
