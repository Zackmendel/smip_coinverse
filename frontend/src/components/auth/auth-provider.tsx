"use client";

import * as React from "react";
import {
  ApiError,
  fetchAuthSession,
  logoutAdminSession,
  requestAuthChallenge,
  setMemoryCsrfToken,
  verifyAuthChallenge,
} from "@/lib/api";
import {
  WalletAdapterError,
  connectSolanaWallet,
  detectPhantomProvider,
  signChallengeWithWallet,
} from "@/lib/solana-wallet";

import type { AuthRole, AuthSessionResponse } from "@/types/api";

export interface AuthContextValue {
  isAuthenticated: boolean;
  isAdmin: boolean;
  role: AuthRole;
  userId: string | null;
  walletAddress: string | null;
  displayLabel: string | null;
  expiresAt: string | null;
  authConfigured: boolean;
  loading: boolean;
  authenticating: boolean;
  error: string | null;
  loginWithPhantom: () => Promise<boolean>;
  logout: () => Promise<void>;
  refreshSession: () => Promise<void>;
  clearError: () => void;
}

const AuthContext = React.createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [role, setRole] = React.useState<AuthRole>("public");
  const [userId, setUserId] = React.useState<string | null>(null);
  const [walletAddress, setWalletAddress] = React.useState<string | null>(null);
  const [displayLabel, setDisplayLabel] = React.useState<string | null>(null);
  const [expiresAt, setExpiresAt] = React.useState<string | null>(null);
  const [authConfigured, setAuthConfigured] = React.useState(true);
  const [loading, setLoading] = React.useState(true);
  const [authenticating, setAuthenticating] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  const isAuthenticated = role === "admin" || role === "subscriber";
  const isAdmin = role === "admin";

  const applySession = React.useCallback((res: AuthSessionResponse) => {
    const authed =
      res.authenticated && (res.role === "admin" || res.role === "subscriber");
    setRole(authed ? res.role : "public");
    setUserId(authed ? (res.user_id ?? null) : null);
    setWalletAddress(authed ? res.wallet_address : null);
    setDisplayLabel(authed ? (res.display_label ?? null) : null);
    setExpiresAt(authed ? res.expires_at : null);
    setAuthConfigured(res.auth_configured);
    setMemoryCsrfToken(authed ? res.csrf_token : null);
  }, []);

  const clearSessionState = React.useCallback(() => {
    setRole("public");
    setUserId(null);
    setWalletAddress(null);
    setDisplayLabel(null);
    setExpiresAt(null);
    setMemoryCsrfToken(null);
  }, []);

  const refreshSession = React.useCallback(async () => {
    try {
      const res = await fetchAuthSession();
      applySession(res);
    } catch {
      clearSessionState();
    } finally {
      setLoading(false);
    }
  }, [applySession, clearSessionState]);

  React.useEffect(() => {
    const controller = new AbortController();
    let active = true;
    fetchAuthSession(controller.signal)
      .then((res) => {
        if (!active) return;
        applySession(res);
      })
      .catch(() => {
        if (!active) return;
        clearSessionState();
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [applySession, clearSessionState]);

  const loginWithPhantom = React.useCallback(async (): Promise<boolean> => {
    setError(null);
    const provider = detectPhantomProvider();
    if (!provider) {
      setError(
        "Phantom wallet was not detected in this browser. Install or unlock Phantom to sign in."
      );
      return false;
    }

    setAuthenticating(true);
    try {
      const pubkey = await connectSolanaWallet(provider);
      const challenge = await requestAuthChallenge(pubkey);
      const signature = await signChallengeWithWallet(provider, challenge.message);
      const verified = await verifyAuthChallenge({
        challengeId: challenge.challenge_id,
        walletAddress: pubkey,
        signature,
      });
      applySession(verified);
      return (
        verified.authenticated &&
        (verified.role === "admin" || verified.role === "subscriber")
      );
    } catch (err) {
      clearSessionState();
      if (err instanceof WalletAdapterError) {
        setError(err.message);
      } else if (err instanceof ApiError) {
        if (err.status === 403) {
          setError("This Solana wallet is not on the SMIP allowlist.");
        } else if (err.status === 401) {
          setError(err.message || "Authentication signature or challenge verification failed.");
        } else if (err.status === 503) {
          setError("Wallet authentication is not configured on the backend.");
        } else {
          setError(err.message);
        }
      } else {
        setError("An unexpected error occurred during wallet authentication.");
      }
      return false;
    } finally {
      setAuthenticating(false);
    }
  }, [applySession, clearSessionState]);

  const logout = React.useCallback(async () => {
    setError(null);
    try {
      await logoutAdminSession();
    } catch {
      // Clear local state even if session already expired server-side.
    } finally {
      clearSessionState();
      const provider = detectPhantomProvider();
      if (provider) {
        try {
          await provider.disconnect();
        } catch {
          // Ignore wallet disconnect errors on logout.
        }
      }
    }
  }, [clearSessionState]);

  const clearError = React.useCallback(() => setError(null), []);

  const value = React.useMemo<AuthContextValue>(
    () => ({
      isAuthenticated,
      isAdmin,
      role,
      userId,
      walletAddress,
      displayLabel,
      expiresAt,
      authConfigured,
      loading,
      authenticating,
      error,
      loginWithPhantom,
      logout,
      refreshSession,
      clearError,
    }),
    [
      isAuthenticated,
      isAdmin,
      role,
      userId,
      walletAddress,
      displayLabel,
      expiresAt,
      authConfigured,
      loading,
      authenticating,
      error,
      loginWithPhantom,
      logout,
      refreshSession,
      clearError,
    ]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = React.useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return ctx;
}
