package org.library.common.dto;

public record ApiResponse<T>(String message, T data) {}
