package org.library.usersbe.model;

public enum Role {
    // Existing rows use ordinal values. Never reorder ADMIN or CLIENT.
    ADMIN, CLIENT, PREMIUM;

    public String apiName() { return this == CLIENT ? "USER" : name(); }
}
