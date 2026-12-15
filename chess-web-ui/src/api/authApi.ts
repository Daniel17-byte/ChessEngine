const API_BASE = process.env.NEXT_PUBLIC_AUTH_API_BASE || "/api/users";

export interface User {
    uuid: string;
    username: string;
    email?: string;
    role: "USER" | "PREMIUM" | "ADMIN";
}

export interface LoginCredentials {
    username: string;
    password: string;
}
export interface Registration extends LoginCredentials {
    email: string;
}

function request(url: string, init: RequestInit) {
    const headers = new Headers(init.headers);
    if (init.method && init.method !== "GET") headers.set("X-Chess-Request", "1");
    return fetch(url, { ...init, headers, credentials: "include", cache: "no-store" });
}

let refreshing: Promise<boolean> | undefined;
async function refresh() {
    const response = await request(API_BASE + "/refresh", { method: "POST" });
    if (response.status === 401) {
        // Another tab may already have rotated the shared cookie.
        const check = await request(API_BASE + "/me", {});
        if (check.status === 401) window.dispatchEvent(new Event("chess-session-ended"));
        return check.ok;
    }
    return response.ok;
}

export async function accountFetch(url: string, init: RequestInit = {}) {
    const response = await request(url, init);
    if (response.status !== 401) return response;
    refreshing ??= refresh().finally(() => { refreshing = undefined; });
    return await refreshing ? request(url, init) : response;
}

async function submit(path: string, data: LoginCredentials): Promise<User | null> {
    const response = await request(API_BASE + path, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
    });
    if (response.status === 429) throw new Error("Too many attempts. Try again in a minute.");
    if (response.status === 409) throw new Error("Username already taken.");
    return response.ok ? response.json() : null;
}

export const register = (user: Registration) => submit("", user);
export const login = (credentials: LoginCredentials) => submit("/authenticate", credentials);

export async function logout() {
    if (refreshing) await refreshing.catch(() => false);
    return (await request(API_BASE + "/logout", { method: "POST" })).ok;
}

export async function getCurrentUser(): Promise<User | null> {
    const response = await accountFetch(API_BASE + "/me");
    return response.ok ? response.json() : null;
}

export async function getAllUsers(): Promise<User[]> {
    const response = await accountFetch(API_BASE);
    return response.ok ? response.json() : [];
}
