"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import {
  ApiError,
  apiBase,
  apiGet,
  apiPostNoUser,
  onUnauthorized,
  setCsrfToken,
  setDevIdentityAllowed,
  type AuthOrganization,
  type AuthSession,
  type DevUser,
  type Me,
} from "@/lib/api";
import { assertPasskey, type AuthenticationOptions, type PasskeyOptions } from "@/lib/webauthn";

const STORAGE_KEY = "dev-user-email";

export type AuthStatus = "loading" | "anonymous" | "needs_organization" | "authenticated";

export interface CurrentUser {
  email: string;
  display_name: string;
}

interface UserState {
  /** Overall state; protected content renders only when "authenticated". */
  status: AuthStatus;
  /** The identity data requests are made as: null until fully authenticated (org chosen). */
  current: CurrentUser | null;
  /** The signed-in account even while an organization still has to be chosen. */
  account: CurrentUser | null;
  ready: boolean;
  organization: AuthOrganization | null;
  organizations: AuthOrganization[];
  loginAvailable: boolean;
  /** True when the server has a WebAuthn relying party configured (HTTPS outside development). */
  passkeyLoginAvailable: boolean;
  /** Local development identity switcher (only when the server reports dev auth). */
  devAuth: boolean;
  users: DevUser[];
  select: (email: string) => void;
  login: (returnTo?: string) => void;
  /** Completes a passkey assertion and returns the server-approved destination. */
  passkeyLogin: (email?: string, returnTo?: string) => Promise<string>;
  logout: () => Promise<void>;
  selectOrganization: (id: string) => Promise<void>;
  authError: string | null;
  /** Live server-side permissions of the active organization (UI hint only; the API enforces). */
  permissions: string[];
  /** False until the /me permission response has settled; route guards must fail open until then. */
  permissionsReady: boolean;
  /** True when /me could not be read. Route guards fail open rather than falsely denying access. */
  permissionsFailed: boolean;
  isPlatformAdmin: boolean;
}

const UserContext = createContext<UserState>({
  status: "loading",
  current: null,
  account: null,
  ready: false,
  organization: null,
  organizations: [],
  loginAvailable: false,
  passkeyLoginAvailable: false,
  devAuth: false,
  users: [],
  select: () => {},
  login: () => {},
  passkeyLogin: async () => "/",
  logout: async () => {},
  selectOrganization: async () => {},
  authError: null,
  permissions: [],
  permissionsReady: false,
  permissionsFailed: false,
  isPlatformAdmin: false,
});

function readStored(): string | null {
  try {
    return window.localStorage.getItem(STORAGE_KEY);
  } catch {
    return null;
  }
}

function writeStored(email: string): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, email);
  } catch {
    /* non-essential convenience (local dev identity only) */
  }
}

function takeAuthError(): string | null {
  const url = new URL(window.location.href);
  const code = url.searchParams.get("auth_error");
  if (code) {
    url.searchParams.delete("auth_error");
    window.history.replaceState(null, "", url.pathname + url.search + url.hash);
  }
  return code;
}

export function loginUrl(returnTo: string): string {
  return `${apiBase()}/api/v1/auth/login?return_to=${encodeURIComponent(returnTo)}`;
}

export function UserProvider({ children }: { children: React.ReactNode }) {
  const [session, setSession] = useState<AuthSession | null>(null);
  const [devUsers, setDevUsers] = useState<DevUser[]>([]);
  const [devEmail, setDevEmail] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [authError, setAuthError] = useState<string | null>(null);
  const [permissions, setPermissions] = useState<string[]>([]);
  const [permissionsReady, setPermissionsReady] = useState(false);
  const [permissionsFailed, setPermissionsFailed] = useState(false);

  const applySession = useCallback((s: AuthSession) => {
    setSession(s);
    setCsrfToken(s.csrf_token);
    setDevIdentityAllowed(!s.authenticated && s.dev_auth_enabled);
  }, []);

  const refresh = useCallback(async () => {
    try {
      const s = await apiGet<AuthSession>("/api/v1/auth/session");
      applySession(s);
      if (!s.authenticated && s.dev_auth_enabled) {
        const list = await apiGet<DevUser[]>("/api/v1/dev/users");
        setDevUsers(list);
        const stored = readStored();
        const manager = list.find((u) => u.roles.includes("category_manager"));
        setDevEmail((list.find((u) => u.email === stored) ?? manager ?? list[0])?.email ?? null);
      }
    } catch (e) {
      setSession(null);
      if (e instanceof ApiError && e.status === 0) setAuthError("unreachable");
    } finally {
      setLoaded(true);
    }
  }, [applySession]);

  useEffect(() => {
    const fromUrl = takeAuthError();
    if (fromUrl) setAuthError(fromUrl);
    void refresh();
  }, [refresh]);

  // Any 401 from a data request means the session ended: show the sign-in state, not stale data.
  useEffect(
    () =>
      onUnauthorized(() => {
        setSession((prev) =>
          prev?.authenticated
            ? { ...prev, authenticated: false, auth_mode: "none", user: null, csrf_token: null }
            : prev,
        );
        setCsrfToken(null);
        setAuthError((e) => e ?? "expired");
      }),
    [],
  );

  const login = useCallback((returnTo = "/") => {
    window.location.assign(loginUrl(returnTo));
  }, []);

  const passkeyLogin = useCallback(async (email?: string, returnTo?: string) => {
    const start = await apiPostNoUser<PasskeyOptions>("/api/v1/auth/passkeys/authenticate/options", {
      email: email?.trim() || null,
      return_to: returnTo ?? null,
    });
    const credential = await assertPasskey(start.options as unknown as AuthenticationOptions);
    const out = await apiPostNoUser<{ return_to: string }>("/api/v1/auth/passkeys/authenticate", {
      challenge_id: start.challenge_id,
      credential,
    });
    return out.return_to;
  }, []);

  const logout = useCallback(async () => {
    let endSession: string | null = null;
    try {
      const out = await apiPostNoUser<{ end_session_url: string | null }>("/api/v1/auth/logout", {});
      endSession = out.end_session_url;
    } catch {
      /* the cookie may already be gone; fall through to the signed-out state */
    }
    setCsrfToken(null);
    if (endSession) window.location.assign(endSession);
    else window.location.assign("/");
  }, []);

  const selectOrganization = useCallback(
    async (id: string) => {
      const s = await apiPostNoUser<AuthSession>("/api/v1/auth/organization", { organization_id: id });
      applySession(s);
      // Organization-scoped data and settings must be reloaded for the new tenant.
      window.location.reload();
    },
    [applySession],
  );

  // Permissions are only used to decide which navigation entries to offer; every API call is
  // authorized again on the server.
  const identityEmail = session?.authenticated ? session.user?.email : devEmail;
  const orgId = session?.organization?.id ?? null;
  useEffect(() => {
    if (!loaded || !identityEmail) {
      setPermissions([]);
      setPermissionsReady(false);
      setPermissionsFailed(false);
      return;
    }
    let cancelled = false;
    setPermissionsReady(false);
    setPermissionsFailed(false);
    apiGet<Me>("/api/v1/me", identityEmail)
      .then((me) => {
        if (cancelled) return;
        setPermissions(me.permissions);
        setPermissionsFailed(false);
      })
      .catch(() => {
        if (cancelled) return;
        setPermissions([]);
        setPermissionsFailed(true);
      })
      .finally(() => !cancelled && setPermissionsReady(true));
    return () => {
      cancelled = true;
    };
  }, [loaded, identityEmail, orgId]);

  const select = useCallback((next: string) => {
    setDevEmail(next);
    writeStored(next);
  }, []);

  const value = useMemo<UserState>(() => {
    const devAuth = !!session && !session.authenticated && session.dev_auth_enabled;
    let status: AuthStatus = "loading";
    let current: CurrentUser | null = null;
    let account: CurrentUser | null = null;
    if (loaded) {
      if (session?.authenticated) {
        account = session.user;
        current = session.needs_organization ? null : session.user;
        status = session.needs_organization ? "needs_organization" : "authenticated";
      } else if (devAuth) {
        const u = devUsers.find((d) => d.email === devEmail) ?? null;
        current = u ? { email: u.email, display_name: u.display_name } : null;
        account = current;
        status = current ? "authenticated" : "anonymous";
      } else {
        status = "anonymous";
      }
    }
    return {
      status,
      current,
      account,
      ready: loaded,
      organization: session?.organization ?? null,
      organizations: session?.organizations ?? [],
      loginAvailable: !!session?.login_available,
      passkeyLoginAvailable: !!session?.passkey_login_available,
      devAuth,
      users: devUsers,
      select,
      login,
      passkeyLogin,
      logout,
      selectOrganization,
      authError,
      permissions,
      permissionsReady,
      permissionsFailed,
      isPlatformAdmin: !!session?.is_platform_admin,
    };
  }, [session, devUsers, devEmail, loaded, authError, permissions, permissionsReady, permissionsFailed, select, login, passkeyLogin, logout, selectOrganization]);

  return <UserContext.Provider value={value}>{children}</UserContext.Provider>;
}

export const useUser = () => useContext(UserContext);
