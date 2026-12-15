package org.library.gamebe;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

import org.library.common.exceptions.ApiExceptionHandler;
import org.library.common.security.ApiHeadersFilter;
import org.springframework.context.annotation.Import;

@Import({ApiExceptionHandler.class, ApiHeadersFilter.class})
@SpringBootApplication
public class GameBeApplication {

    public static void main(String[] args) {
        SpringApplication.run(GameBeApplication.class, args);
    }

}
