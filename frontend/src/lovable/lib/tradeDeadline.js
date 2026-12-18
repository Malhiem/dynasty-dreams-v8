// Response-deadline options for trades. Keys match backend/services/trade_deadline.py.
export const DEADLINE_OPTIONS = [
  { value: "30m", label: "30 minutes" },
  { value: "1h", label: "1 hour" },
  { value: "2h", label: "2 hours" },
  { value: "4h", label: "4 hours" },
  { value: "6h", label: "6 hours" },
  { value: "12h", label: "12 hours" },
  { value: "1d", label: "1 day" },
  { value: "2d", label: "2 days" },
  { value: "3d", label: "3 days" },
  { value: "5d", label: "5 days" },
  { value: "1w", label: "1 week" },
  { value: "indefinite", label: "Indefinite" },
];

// "Expires in 3h 20m" / "No deadline" for a trade's response_expires_at.
export function deadlineText(expiresAt, now = Date.now()) {
  if (!expiresAt) return "No deadline";
  const ms = new Date(expiresAt).getTime() - now;
  if (Number.isNaN(ms)) return "No deadline";
  if (ms <= 0) return "Expired";
  const mins = Math.round(ms / 60000);
  if (mins < 60) return `Expires in ${Math.max(mins, 1)}m`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `Expires in ${hrs}h ${mins % 60}m`;
  const days = Math.floor(hrs / 24);
  return `Expires in ${days}d ${hrs % 24}h`;
}
