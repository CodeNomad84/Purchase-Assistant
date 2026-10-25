"use client";

import { createContext, useContext, useEffect, useState } from "react";
import { apiGet, type DevUser } from "@/lib/api";

const STORAGE_KEY = "dev-user-email";

interface UserState {
  users: DevUser[];
  current: DevUser | null;
  ready: boolean;
  select: (email: string) => void;
}

const UserContext = createContext<UserState>({
  users: [],
  current: null,
  ready: false,
  select: () => {},
});

function readStored(): string | null {
  try {
    return window.localStorage.getItem(STORAGE_KEY);
  } catch {
    return null; // storage can be unavailable (private mode); fall back to the default user
  }
}

function writeStored(email: string): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, email);
  } catch {
    /* non-essential convenience */
  }
}

export function UserProvider({ children }: { children: React.ReactNode }) {
  const [users, setUsers] = useState<DevUser[]>([]);
  const [email, setEmail] = useState<string | null>(null);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    let cancelled = false;
    apiGet<DevUser[]>("/api/v1/dev/users")
      .then((list) => {
        if (cancelled) return;
        setUsers(list);
        const stored = readStored();
        const manager = list.find((u) => u.roles.includes("category_manager"));
        const initial =
          list.find((u) => u.email === stored) ?? manager ?? list[0] ?? null;
        setEmail(initial?.email ?? null);
      })
      .catch(() => {
        if (!cancelled) setUsers([]);
      })
      .finally(() => {
        if (!cancelled) setReady(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const select = (next: string) => {
    setEmail(next);
    writeStored(next);
  };

  const current = users.find((u) => u.email === email) ?? null;
  return (
    <UserContext.Provider value={{ users, current, ready, select }}>
      {children}
    </UserContext.Provider>
  );
}

export const useUser = () => useContext(UserContext);
