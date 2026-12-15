package org.library.common.dto;

public record ApiError(int status, String error, String message, String requestId) {}
