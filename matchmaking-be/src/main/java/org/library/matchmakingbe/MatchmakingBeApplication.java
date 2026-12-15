package org.library.matchmakingbe;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

import org.library.common.exceptions.ApiExceptionHandler;
import org.library.common.security.ApiHeadersFilter;
import org.springframework.context.annotation.Import;

@Import({ApiExceptionHandler.class, ApiHeadersFilter.class, org.library.common.security.AccountAccess.class})
@SpringBootApplication
public class MatchmakingBeApplication {

    public static void main(String[] args) {
        SpringApplication.run(MatchmakingBeApplication.class, args);
    }

}
