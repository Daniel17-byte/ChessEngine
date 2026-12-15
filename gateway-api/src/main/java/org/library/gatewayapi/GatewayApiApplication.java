package org.library.gatewayapi;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

import org.library.common.exceptions.ApiExceptionHandler;
import org.library.common.security.ApiHeadersFilter;
import org.springframework.context.annotation.Import;

@Import({ApiExceptionHandler.class, ApiHeadersFilter.class})
@SpringBootApplication
public class GatewayApiApplication {

    public static void main(String[] args) {
        SpringApplication.run(GatewayApiApplication.class, args);
    }

}
