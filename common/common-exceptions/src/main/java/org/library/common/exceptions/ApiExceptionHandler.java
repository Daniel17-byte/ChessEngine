package org.library.common.exceptions;

import org.library.common.dto.ApiError;
import org.library.common.security.ApiHeadersFilter;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.*;
import org.springframework.web.ErrorResponse;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.context.request.WebRequest;
import org.springframework.web.servlet.mvc.method.annotation.ResponseEntityExceptionHandler;

@RestControllerAdvice
public class ApiExceptionHandler extends ResponseEntityExceptionHandler {
    private static final Logger LOG = LoggerFactory.getLogger(ApiExceptionHandler.class);

    @Override
    protected ResponseEntity<Object> handleExceptionInternal(Exception ex, Object body, HttpHeaders headers,
                                                             HttpStatusCode status, WebRequest request) {
        return super.handleExceptionInternal(ex, error(status, request), headers, status, request);
    }

    @ExceptionHandler(Exception.class)
    public ResponseEntity<ApiError> unexpected(Exception ex, WebRequest request) {
        HttpStatusCode status = ex instanceof ErrorResponse response
                ? response.getStatusCode() : HttpStatus.INTERNAL_SERVER_ERROR;
        ApiError body = error(status, request);
        if (status.is5xxServerError()) LOG.error("Request {} failed", body.requestId(), ex);
        return ResponseEntity.status(status).body(body);
    }

    private ApiError error(HttpStatusCode code, WebRequest request) {
        HttpStatus status = HttpStatus.resolve(code.value());
        String id = (String) request.getAttribute(ApiHeadersFilter.REQUEST_ID, WebRequest.SCOPE_REQUEST);
        return new ApiError(code.value(), status == null ? "REQUEST_FAILED" : status.name(),
                status == null ? "Request failed" : status.getReasonPhrase(), id);
    }
}
