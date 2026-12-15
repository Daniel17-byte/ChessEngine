package org.library.usersbe;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

import org.library.common.exceptions.ApiExceptionHandler;
import org.library.common.security.ApiHeadersFilter;
import org.springframework.context.annotation.Import;

@Import({ApiExceptionHandler.class, ApiHeadersFilter.class})
@org.springframework.scheduling.annotation.EnableScheduling
@SpringBootApplication
public class UsersBeApplication {

    public static void main(String[] args) {
        SpringApplication.run(UsersBeApplication.class, args);
    }

}
