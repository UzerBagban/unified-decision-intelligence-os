import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { ApiError, apiClient, setApiToken } from '../api/client';
import type { LoginRequest, Role, UserProfileResponse } from '../api/types';

export interface DateRange {
  startDate: string;
  endDate: string;
}

export interface WorkspaceContextValue {
  user: UserProfileResponse | null;
  token: string | null;
  isAuthenticated: boolean;
  isAuthLoading: boolean;
  isDemoAuthEnabled: boolean;
  authError: string | null;
  sessionNotice: string | null;
  clearSessionNotice: () => void;
  dateRange: DateRange;
  setDateRange: (range: DateRange) => void;
  login: (payload: LoginRequest) => Promise<UserProfileResponse>;
  logout: () => void;
  switchDemoRole: (role: Role) => Promise<void>;
  selectedAccountId: string | null;
  selectedAnomalyId: string | null;
  setAccountId: (accountId: string | null) => void;
  setAnomalyId: (anomalyId: string | null) => void;
  navigateToAccount: (accountId: string) => void;
  navigateToAnomaly: (anomalyId: string) => void;
}

const TOKEN_STORAGE_KEY = 'udios_auth_token';
const USER_STORAGE_KEY = 'udios_auth_user';

const IS_DEMO_AUTH_ENABLED =
  import.meta.env.VITE_ENABLE_DEMO_AUTH === 'true' || Boolean(import.meta.env.DEV);

const DEMO_EMAILS_BY_ROLE: Record<Role, string> = {
  Viewer: 'viewer@udios.local',
  Analyst: 'analyst@udios.local',
  CSM: 'csm@udios.local',
  Admin: 'admin@udios.local',
};

function formatIsoDate(date: Date): string {
  return date.toISOString().slice(0, 10);
}

function getDefaultDateRange(): DateRange {
  const end = new Date();
  const start = new Date(end);
  start.setDate(end.getDate() - 30);
  return {
    startDate: formatIsoDate(start),
    endDate: formatIsoDate(end),
  };
}

function readStoredToken(): string | null {
  try {
    return window.localStorage.getItem(TOKEN_STORAGE_KEY);
  } catch {
    return null;
  }
}

function readStoredUser(): UserProfileResponse | null {
  try {
    const raw = window.localStorage.getItem(USER_STORAGE_KEY);
    if (!raw) {
      return null;
    }
    const parsed: unknown = JSON.parse(raw);
    if (
      typeof parsed === 'object' &&
      parsed !== null &&
      'user_id' in parsed &&
      'tenant_id' in parsed &&
      'email' in parsed &&
      'full_name' in parsed &&
      'role' in parsed
    ) {
      const candidate = parsed as Record<string, unknown>;
      const role = candidate.role;
      if (
        typeof candidate.user_id === 'string' &&
        typeof candidate.tenant_id === 'string' &&
        typeof candidate.email === 'string' &&
        typeof candidate.full_name === 'string' &&
        (role === 'Viewer' || role === 'Analyst' || role === 'CSM' || role === 'Admin')
      ) {
        return {
          user_id: candidate.user_id,
          tenant_id: candidate.tenant_id,
          email: candidate.email,
          full_name: candidate.full_name,
          role,
          is_active: typeof candidate.is_active === 'boolean' ? candidate.is_active : true,
        };
      }
    }
    return null;
  } catch {
    return null;
  }
}

function persistAuth(token: string | null, user: UserProfileResponse | null): void {
  try {
    if (token && user) {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, token);
      window.localStorage.setItem(USER_STORAGE_KEY, JSON.stringify(user));
    } else {
      window.localStorage.removeItem(TOKEN_STORAGE_KEY);
      window.localStorage.removeItem(USER_STORAGE_KEY);
    }
  } catch {
    // Ignore storage quota or privacy mode errors
  }
}

const WorkspaceContext = createContext<WorkspaceContextValue | undefined>(undefined);

export function WorkspaceProvider({ children }: { children: ReactNode }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();

  const [token, setToken] = useState<string | null>(() => {
    const stored = readStoredToken();
    setApiToken(stored);
    return stored;
  });
  const [user, setUser] = useState<UserProfileResponse | null>(() =>
    readStoredToken() ? readStoredUser() : null,
  );
  const [isAuthLoading, setIsAuthLoading] = useState<boolean>(() => Boolean(readStoredToken()));
  const [authError, setAuthError] = useState<string | null>(null);
  const [sessionNotice, setSessionNotice] = useState<string | null>(null);
  const [dateRange, setDateRange] = useState<DateRange>(getDefaultDateRange);

  const clearSessionNotice = useCallback(() => {
    setSessionNotice(null);
  }, []);

  useEffect(() => {
    if (!token) {
      setApiToken(null);
      return;
    }

    let cancelled = false;
    setApiToken(token);

    apiClient.auth
      .me()
      .then((profile) => {
        if (!cancelled) {
          setUser(profile);
          persistAuth(token, profile);
          setAuthError(null);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          if (err instanceof ApiError && err.status === 401) {
            setToken(null);
            setUser(null);
            setApiToken(null);
            persistAuth(null, null);
          }
          setAuthError(err instanceof Error ? err.message : 'Session verification failed.');
        }
      })
      .finally(() => {
        if (!cancelled) {
          setIsAuthLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [token]);

  const login = useCallback(async (payload: LoginRequest): Promise<UserProfileResponse> => {
    setIsAuthLoading(true);
    setAuthError(null);
    try {
      const res = await apiClient.auth.login(payload);
      setApiToken(res.access_token);
      setToken(res.access_token);
      setUser(res.user);
      setSessionNotice(`Signed in as ${res.user.full_name} (${res.user.role}).`);
      persistAuth(res.access_token, res.user);
      return res.user;
    } catch (err: unknown) {
      const message = err instanceof Error ? err.message : 'Authentication failed.';
      setAuthError(message);
      throw err;
    } finally {
      setIsAuthLoading(false);
    }
  }, []);

  const logout = useCallback(() => {
    setApiToken(null);
    setToken(null);
    setUser(null);
    setAuthError(null);
    setSessionNotice(null);
    persistAuth(null, null);
  }, []);

  const switchDemoRole = useCallback(
    async (role: Role): Promise<void> => {
      if (!IS_DEMO_AUTH_ENABLED) {
        const msg = 'Demo persona switching is disabled in this environment.';
        setAuthError(msg);
        throw new Error(msg);
      }
      const demoPassword =
        typeof import.meta.env.VITE_DEMO_PASSWORD === 'string'
          ? import.meta.env.VITE_DEMO_PASSWORD
          : '';
      if (!demoPassword) {
        const msg =
          'Demo quick-switch requires VITE_DEMO_PASSWORD to be configured, or sign in via email/password.';
        setAuthError(msg);
        throw new Error(msg);
      }
      await login({ email: DEMO_EMAILS_BY_ROLE[role], password: demoPassword });
    },
    [login],
  );

  const selectedAccountId = searchParams.get('account_id');
  const selectedAnomalyId = searchParams.get('anomaly_id');

  const setAccountId = useCallback(
    (accountId: string | null) => {
      const next = new URLSearchParams(searchParams);
      if (accountId && accountId.trim()) {
        next.set('account_id', accountId.trim());
      } else {
        next.delete('account_id');
      }
      setSearchParams(next, { replace: true });
    },
    [searchParams, setSearchParams],
  );

  const setAnomalyId = useCallback(
    (anomalyId: string | null) => {
      const next = new URLSearchParams(searchParams);
      if (anomalyId && anomalyId.trim()) {
        next.set('anomaly_id', anomalyId.trim());
      } else {
        next.delete('anomaly_id');
      }
      setSearchParams(next, { replace: true });
    },
    [searchParams, setSearchParams],
  );

  const navigateToAccount = useCallback(
    (accountId: string) => {
      navigate(`/churn?account_id=${encodeURIComponent(accountId)}`);
    },
    [navigate],
  );

  const navigateToAnomaly = useCallback(
    (anomalyId: string) => {
      navigate(`/kpis?anomaly_id=${encodeURIComponent(anomalyId)}`);
    },
    [navigate],
  );

  const value = useMemo<WorkspaceContextValue>(
    () => ({
      user,
      token,
      isAuthenticated: Boolean(token && user),
      isAuthLoading,
      isDemoAuthEnabled: IS_DEMO_AUTH_ENABLED,
      authError,
      sessionNotice,
      clearSessionNotice,
      dateRange,
      setDateRange,
      login,
      logout,
      switchDemoRole,
      selectedAccountId,
      selectedAnomalyId,
      setAccountId,
      setAnomalyId,
      navigateToAccount,
      navigateToAnomaly,
    }),
    [
      user,
      token,
      isAuthLoading,
      authError,
      sessionNotice,
      clearSessionNotice,
      dateRange,
      login,
      logout,
      switchDemoRole,
      selectedAccountId,
      selectedAnomalyId,
      setAccountId,
      setAnomalyId,
      navigateToAccount,
      navigateToAnomaly,
    ],
  );

  return <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useWorkspace(): WorkspaceContextValue {
  const ctx = useContext(WorkspaceContext);
  if (!ctx) {
    throw new Error('useWorkspace must be used within a WorkspaceProvider');
  }
  return ctx;
}
