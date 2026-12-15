"use client";

import React, { createContext, useContext, useEffect, useRef, useState } from "react";
import * as auth from "../api/authApi";

type User = auth.User & { color: "white" | "black" };

interface AuthContextType {
    user: User | null;
    isLoading: boolean;
    isAuthenticated: boolean;
    error: string | null;
    login: (credentials: auth.LoginCredentials) => Promise<boolean>;
    register: (user: auth.Registration) => Promise<boolean>;
    logout: () => Promise<boolean>;
    isBoardFlipped: boolean;
}

export const AuthContext = createContext<AuthContextType | undefined>(undefined);

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
    const [user, setUser] = useState<User | null>(null);
    const [isLoading, setLoading] = useState(true);
    const [error, setError] = useState<string | null>(null);
    const generation = useRef(0);
    const changing = useRef(false);

    function identity(account: auth.User | null) {
        setUser(account ? { ...account, color: "white" } : null);
        try {
            sessionStorage.removeItem("token");
            if (account) {
                const { uuid, username } = account;
                sessionStorage.setItem("user", JSON.stringify({ uuid, username }));
            } else sessionStorage.removeItem("user");
        } catch { /* Storage may be disabled. */ }
    }

    useEffect(() => {
        function clear() {
            generation.current++;
            identity(null);
            setLoading(false);
        }
        async function restore() {
            if (changing.current) return;
            const id = ++generation.current;
            try {
                const account = await auth.getCurrentUser();
                if (id === generation.current) identity(account);
            } catch {
                if (id === generation.current) identity(null);
            } finally {
                if (id === generation.current) setLoading(false);
            }
        }
        window.addEventListener("chess-session-ended", clear);
        window.addEventListener("focus", restore);
        void restore();
        return () => {
            generation.current++;
            window.removeEventListener("chess-session-ended", clear);
            window.removeEventListener("focus", restore);
        };
    }, []);

    async function authenticate(action: () => Promise<auth.User | null>, fallback: string) {
        changing.current = true;
        const id = ++generation.current;
        setLoading(true);
        setError(null);
        try {
            const account = await action();
            if (id !== generation.current) return false;
            if (!account) { setError(fallback); return false; }
            identity(account);
            return true;
        } catch (e) {
            setError(e instanceof Error ? e.message : fallback);
            return false;
        } finally {
            changing.current = false;
            if (id === generation.current) setLoading(false);
        }
    }

    async function logout() {
        generation.current++;
        changing.current = true;
        const success = await auth.logout().catch(() => false);
        changing.current = false;
        if (!success) {
            setError("Logout failed. Please retry.");
            return false;
        }
        identity(null);
        return true;
    }

    return <AuthContext.Provider value={{
        user, isLoading, isAuthenticated: !!user, error, logout, isBoardFlipped: user?.color === "black",
        login: credentials => authenticate(() => auth.login(credentials), "Invalid username or password"),
        register: data => authenticate(() => auth.register(data), "Registration failed"),
    }}>{children}</AuthContext.Provider>;
};

export const useAuth = () => {
    const context = useContext(AuthContext);
    if (!context) throw new Error("useAuth must be used within AuthProvider");
    return context;
};
