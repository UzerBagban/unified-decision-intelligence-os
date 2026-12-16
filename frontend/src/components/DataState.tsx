import type { ReactNode } from 'react';
import { AlertCircle, Inbox, Loader2, RefreshCw } from 'lucide-react';

export interface LoadingStateProps {
  message?: string;
  className?: string;
}

export function LoadingState({
  message = 'Loading data...',
  className = '',
}: LoadingStateProps) {
  return (
    <div
      className={`udios-state udios-state--loading ${className}`.trim()}
      role="status"
      aria-live="polite"
    >
      <Loader2 size={24} className="udios-state__spinner" aria-hidden="true" />
      <p className="udios-state__message">{message}</p>
    </div>
  );
}

export interface EmptyStateProps {
  title?: string;
  description?: string;
  action?: ReactNode;
  className?: string;
}

export function EmptyState({
  title = 'No matching records',
  description = 'Adjust your filters or date range to inspect additional data.',
  action,
  className = '',
}: EmptyStateProps) {
  return (
    <div
      className={`udios-state udios-state--empty ${className}`.trim()}
      role="status"
      aria-live="polite"
    >
      <Inbox size={28} className="udios-state__icon" aria-hidden="true" />
      <h2 className="udios-state__title">{title}</h2>
      <p className="udios-state__message">{description}</p>
      {action ? <div className="udios-state__action">{action}</div> : null}
    </div>
  );
}

export interface ErrorStateProps {
  title?: string;
  message: string;
  onRetry?: () => void;
  retryLabel?: string;
  className?: string;
}

export function ErrorState({
  title = 'Unable to load data',
  message,
  onRetry,
  retryLabel = 'Retry',
  className = '',
}: ErrorStateProps) {
  return (
    <div
      className={`udios-state udios-state--error ${className}`.trim()}
      role="alert"
    >
      <AlertCircle size={28} className="udios-state__icon" aria-hidden="true" />
      <h2 className="udios-state__title">{title}</h2>
      <p className="udios-state__message">{message}</p>
      {onRetry ? (
        <div className="udios-state__action">
          <button type="button" className="udios-btn udios-btn--secondary" onClick={onRetry}>
            <RefreshCw size={15} aria-hidden="true" />
            <span>{retryLabel}</span>
          </button>
        </div>
      ) : null}
    </div>
  );
}
