package org.library.paymentbe;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

import org.library.common.exceptions.ApiExceptionHandler;
import org.library.common.security.ApiHeadersFilter;
import org.springframework.context.annotation.Import;

@Import({ApiExceptionHandler.class, ApiHeadersFilter.class, org.library.common.security.AccountAccess.class})
@SpringBootApplication
public class PaymentBeApplication {
    public static void main(String[] args) {
        SpringApplication.run(PaymentBeApplication.class, args);
    }
}
