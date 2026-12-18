import {
  AlertOctagon,
  AlertTriangle,
  CheckCircle2,
  Clock,
  Info,
  XCircle,
  type LucideIcon,
} from 'lucide-react';

export type BadgeTone = 'critical' | 'warning' | 'info' | 'success' | 'neutral';

export interface SeverityBadgeProps {
  severity: string;
  label?: string;
  className?: string;
}

interface ToneConfig {
  tone: BadgeTone;
  Icon: LucideIcon;
  defaultLabel: string;
}

const SEVERITY_MAP: Record<string, ToneConfig> = {
  critical: { tone: 'critical', Icon: AlertOctagon, defaultLabel: 'Critical' },
  high: { tone: 'critical', Icon: AlertOctagon, defaultLabel: 'High' },
  breach: { tone: 'critical', Icon: AlertOctagon, defaultLabel: 'Breach' },
  failed: { tone: 'critical', Icon: XCircle, defaultLabel: 'Failed' },
  rejected: { tone: 'critical', Icon: XCircle, defaultLabel: 'Rejected' },
  warning: { tone: 'warning', Icon: AlertTriangle, defaultLabel: 'Warning' },
  medium: { tone: 'warning', Icon: AlertTriangle, defaultLabel: 'Medium' },
  pending: { tone: 'warning', Icon: Clock, defaultLabel: 'Pending' },
  open: { tone: 'warning', Icon: Clock, defaultLabel: 'Open' },
  info: { tone: 'info', Icon: Info, defaultLabel: 'Info' },
  low: { tone: 'info', Icon: Info, defaultLabel: 'Low' },
  normal: { tone: 'success', Icon: CheckCircle2, defaultLabel: 'Normal' },
  healthy: { tone: 'success', Icon: CheckCircle2, defaultLabel: 'Healthy' },
  approved: { tone: 'success', Icon: CheckCircle2, defaultLabel: 'Approved' },
  resolved: { tone: 'success', Icon: CheckCircle2, defaultLabel: 'Resolved' },
  completed: { tone: 'success', Icon: CheckCircle2, defaultLabel: 'Completed' },
  success: { tone: 'success', Icon: CheckCircle2, defaultLabel: 'Success' },
  active: { tone: 'success', Icon: CheckCircle2, defaultLabel: 'Active' },
};

function resolveTone(severity: string): ToneConfig {
  const normalized = severity.trim().toLowerCase();
  if (normalized in SEVERITY_MAP) {
    return SEVERITY_MAP[normalized];
  }
  const formatted = normalized ? normalized.charAt(0).toUpperCase() + normalized.slice(1) : 'Unknown';
  return {
    tone: 'neutral',
    Icon: Info,
    defaultLabel: formatted,
  };
}

export function SeverityBadge({ severity, label, className = '' }: SeverityBadgeProps) {
  const { tone, Icon, defaultLabel } = resolveTone(severity);
  const text = label ?? defaultLabel;

  return (
    <span
      className={`udios-badge udios-badge--${tone} ${className}`.trim()}
      data-severity={severity.toLowerCase()}
    >
      <Icon size={14} strokeWidth={2.25} aria-hidden="true" className="udios-badge__icon" />
      <span className="udios-badge__label">{text}</span>
    </span>
  );
}
